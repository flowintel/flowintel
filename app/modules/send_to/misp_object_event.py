import time
import uuid
import logging

from pymisp import MISPAttribute, MISPEvent, MISPObject, MISPObjectReference, PyMISP
from pymisp.exceptions import InvalidMISPObjectAttribute, InvalidMISPObject, NewAttributeError

from app.utils.tls import misp_ssl


logger = logging.getLogger(__name__)
logger.setLevel(logging.WARNING)
logging.getLogger("pymisp").setLevel(logging.WARNING)

module_config = {
    "connector": "misp",
    "case_task": "case",
    "description": "Create or modify an event using misp-object present in the current case. Objects that use the MISP 'report' template are also pushed as MISP Event Reports."
}

# MISP 'report' object template UUID. Objects of this template are mirrored as
# MISP Event Reports in addition to being synced as regular MISP objects.
REPORT_TEMPLATE_UUID = "70a68471-df22-4e3f-aa1a-5a3be19f82df"

# Stable namespace used to derive deterministic UUIDs for the MISP Event Reports
# we create from report objects. Using a deterministic UUID keyed on the local
# object id allows us to update the matching EventReport on re-sync instead of
# accumulating duplicates.
_EVENT_REPORT_NAMESPACE = uuid.UUID("5a3be19f-82df-4e3f-aa1a-70a68471df22")


def _object_attribute_relation(attr):
    return attr.get("object_relation") or attr.get("type")


def _object_attribute_kwargs(attr):
    kwargs = {
        "to_ids": attr.get("ids_flag", False),
        "comment": attr.get("comment") or "",
    }
    if attr.get("type"):
        # PyMISP can infer the type only when the local object template is known.
        # Flowintel already stores the attribute type, so pass it explicitly for
        # custom or missing templates.
        kwargs["type"] = attr["type"]
    if attr.get("first_seen"):
        kwargs["first_seen"] = attr["first_seen"]
    if attr.get("last_seen"):
        kwargs["last_seen"] = attr["last_seen"]
    return kwargs


def _add_misp_object_attribute(misp_object, attr):
    return misp_object.add_attribute(
        _object_attribute_relation(attr),
        value=attr.get("value"),
        **_object_attribute_kwargs(attr)
    )


def bump_event_timestamp(event):
    """Set the event timestamp to the current epoch second."""
    event.timestamp = int(time.time())
    return event


def event_creation_options(instance, payload, default_info):
    """Validate metadata for a new event before making any MISP writes."""
    payload = payload or {}
    for flag in ("create_extended_event", "update_existing_only"):
        if flag in payload and type(payload[flag]) is not bool:
            raise ValueError(f"{flag} must be a boolean")
    if instance.get("identifier") and not payload.get("create_extended_event"):
        if {"event_info", "distribution", "sharing_group_id"} & payload.keys():
            raise ValueError("Event Info and distribution can only be set when creating a MISP event")
    info = payload.get("event_info", default_info)
    if not isinstance(info, str) or not info.strip() or len(info.strip()) > 255:
        raise ValueError("MISP event Info must contain between 1 and 255 characters")
    options = {"info": info.strip()}
    if "distribution" in payload:
        distribution = payload["distribution"]
        if type(distribution) is not int or distribution not in range(5):
            raise ValueError("Invalid MISP event distribution")
        options["distribution"] = distribution
    group_id = payload.get("sharing_group_id")
    if options.get("distribution") == 4:
        if type(group_id) is not int or group_id <= 0:
            raise ValueError("Choose a valid MISP sharing group")
        options["sharing_group_id"] = group_id
    elif group_id is not None:
        raise ValueError("A sharing group requires Sharing group distribution")
    return options


def new_event(options):
    return MISPEvent(**({"distribution": 0} | options))


def create_extended_event(misp, base_event, options):
    """Create a new event extending the provided base event."""
    base_extends_uuid = getattr(base_event, "extends_uuid", None) or (base_event.get("extends_uuid") if hasattr(base_event, "get") else None)
    if base_extends_uuid:
        return {"message": "The current MISP event is already an extended event"}

    # Older callers may extend an event without proposing a distribution.
    # In that case carry both values from the base, including distribution 0.
    if "distribution" not in options:
        distribution = base_event.get("distribution")
        if distribution is not None:
            options = options | {"distribution": distribution}
            if str(distribution) == "4":
                options["sharing_group_id"] = base_event.get("sharing_group_id")
    extended_event = new_event(options)

    base_uuid = getattr(base_event, "uuid", None) or (base_event.get("uuid") if hasattr(base_event, "get") else None)
    if base_uuid:
        extended_event.extends_uuid = base_uuid

    base_threat = getattr(base_event, "threat_level_id", None) or (base_event.get("threat_level_id") if hasattr(base_event, "get") else None)
    if base_threat:
        extended_event.threat_level_id = base_threat

    base_analysis = getattr(base_event, "analysis", None) or (base_event.get("analysis") if hasattr(base_event, "get") else None)
    if base_analysis is not None:
        extended_event.analysis = base_analysis

    return misp.add_event(extended_event, pythonify=True)


def create_object(misp, object, event_id):
    misp_object = MISPObject(object["name"], standalone=False)
    attr_uuid_list = list()
    for attr in object["attributes"]:
        try:
            loc_attr = _add_misp_object_attribute(misp_object, attr)
        except NewAttributeError as e:
            # Value doesn't match the type expected by the object template.
            # Skip the attribute rather than aborting the entire export.
            logger.warning(
                "Skipped attribute %s (relation=%s, type=%s, value=%r): %s",
                attr.get("id"), _object_attribute_relation(attr), attr.get("type"), attr.get("value"), e,
            )
            continue
        if not loc_attr:
            continue
        attr_uuid_list.append({
            "attribute_id": attr["id"],
            "uuid": loc_attr.uuid
        })         # Need to save uuid of attr for later update
    if not misp_object.attributes:
        # Every attribute was skipped — don't push an empty object to MISP.
        return misp_object, attr_uuid_list, {
            "errors": f"Object '{object['name']}' has no valid attributes after filtering"
        }
    res = misp.add_object(event_id, misp_object)
    return misp_object, attr_uuid_list, res


def _object_response_value(response, field):
    payload = response
    if isinstance(payload, dict):
        payload = payload.get("Object", payload)
    if isinstance(payload, dict):
        return payload.get(field)
    return getattr(payload, field, None)


def manage_object_creation(misp, event, object, object_uuid_list):
    misp_object, attr_uuid_list, res = create_object(misp, object, event.id)
    if "errors" in res:
        return res, object_uuid_list
    remote_uuid = _object_response_value(res, "uuid") or misp_object.uuid
    remote_id = _object_response_value(res, "id") or getattr(misp_object, "id", None)
    object_uuid_list[object["id"]] = {      # Get uuid of object and attr to update later
        "attributes": attr_uuid_list,
        "uuid": remote_uuid,
        "remote_id": remote_id,
    }
    return "", object_uuid_list

def all_object_to_misp(misp, event, objects, object_uuid_list, selected_attr_ids=None):
    details = []
    selected_attr_ids = set(str(i) for i in (selected_attr_ids or []))
    for object in objects:
        try:
            loc_object = event.get_object_by_uuid(object["uuid"])
            attr_uuid_list = list()
            object_attrs = object["attributes"]
            if selected_attr_ids:
                object_attrs = [attr for attr in object_attrs if str(attr.get("id", "")) in selected_attr_ids]
            for attr in object_attrs:
                try:
                    attribute = loc_object.get_attribute_by_uuid(attr["uuid"])
                    flag_modif = False
                    if not attr["value"] == attribute.value:
                        attribute.value = attr["value"]
                        flag_modif = True
                    if attribute.get("comment"):
                        if not attr["comment"] == attribute.comment:
                            attribute.comment = attr["comment"]
                            flag_modif = True
                    else:
                        if attr.get("comment"):
                            attribute.comment = attr["comment"]
                            flag_modif = True
                    if attribute.get("first_seen"):
                        if not attr["first_seen"] == attribute.first_seen:
                            attribute.first_seen = attr["first_seen"]
                            flag_modif = True
                    else:
                        if attr.get("first_seen"):
                            attribute.first_seen = attr["first_seen"]
                            flag_modif = True
                    if attribute.get("last_seen"):
                        if not attr["last_seen"] == attribute.last_seen:
                            attribute.last_seen = attr["last_seen"]
                            flag_modif = True
                    else:
                        if attr.get("last_seen"):
                            attribute.last_seen = attr["last_seen"]
                            flag_modif = True
                    if not attr["ids_flag"] == attribute.to_ids:
                        attribute.to_ids = attr["ids_flag"]
                        flag_modif = True

                    if flag_modif:
                        res = misp.update_attribute(attribute)
                        if "errors" in res:
                            details.append({"name": object.get("name", str(object.get("id", ""))), "status": "error", "error": str(res.get("errors", "update failed"))})
                            continue
                except (InvalidMISPObjectAttribute, NewAttributeError):
                    # Object exist but not this attribute, or value type mismatch
                    try:
                        loc_attr = _add_misp_object_attribute(loc_object, attr)
                    except NewAttributeError:
                        continue
                    if not loc_attr:
                        continue
                    attr_uuid_list.append({
                        "attribute_id": attr["id"],
                        "uuid": loc_attr.uuid
                    })
                    res = misp.update_object(loc_object)
                    if "errors" in res:
                        details.append({"name": object.get("name", str(object.get("id", ""))), "status": "error", "error": str(res.get("errors", "update failed"))})
                        continue
            if attr_uuid_list:
                object_uuid_list[object["id"]] = {
                    "attributes": attr_uuid_list,
                    "uuid": loc_object.uuid
                }
            details.append({"name": object.get("name", str(object.get("id", ""))), "status": "success", "error": None})
        except InvalidMISPObject:
            # Object not found or not exist, Create a new one
            res, object_uuid_list = manage_object_creation(misp, event, object, object_uuid_list)
            if "errors" in res:
                details.append({"name": object.get("name", str(object.get("id", ""))), "status": "error", "error": str(res.get("errors", "creation failed"))})
            else:
                details.append({"name": object.get("name", str(object.get("id", ""))), "status": "success", "error": None})
    return details, object_uuid_list


def _object_local_id(object):
    return object.get("object_id") or object.get("id")


def _object_sync_result(object_uuid_list, object_id):
    for key in (object_id, str(object_id)):
        if key in object_uuid_list:
            return object_uuid_list[key]
    try:
        key = int(object_id)
        if key in object_uuid_list:
            return object_uuid_list[key]
    except Exception:
        pass
    return {}


def _object_uuid_from_sync_result(object_uuid_list, object_id):
    sync_result = _object_sync_result(object_uuid_list, object_id)
    if sync_result:
        return sync_result.get("uuid")
    return None


def _build_remote_uuid_map(objects, object_uuid_list):
    remote_uuid_by_local_id = {}
    for object in objects or []:
        object_id = _object_local_id(object)
        if object_id is None:
            continue
        # UUIDs returned by this send must win over payload mappings, which may
        # point to an event that was deleted and recreated.
        remote_uuid = _object_uuid_from_sync_result(object_uuid_list, object_id) or object.get("uuid")
        if remote_uuid:
            remote_uuid_by_local_id[str(object_id)] = remote_uuid
    return remote_uuid_by_local_id


def _refresh_event(misp, event):
    event_id = event.get("id") if hasattr(event, "get") else getattr(event, "id", None)
    if not event_id:
        return event
    refreshed = misp.get_event(event_id, pythonify=True)
    if isinstance(refreshed, dict) and refreshed.get("errors"):
        return event
    return refreshed


def _event_object_by_uuid(event, object_uuid):
    if not object_uuid:
        return None
    try:
        return event.get_object_by_uuid(object_uuid)
    except InvalidMISPObject:
        return None


def sync_object_references(misp, event, objects, object_uuid_list, standalone_attr_uuid_list=None):
    """Push local Flowintel object relationships as MISP ObjectReference rows."""
    if not objects:
        return []

    details = []
    remote_uuid_by_local_id = _build_remote_uuid_map(objects, object_uuid_list)
    remote_attr_uuid_by_local_id = {}
    for object in objects:
        for attribute in object.get("attributes", []) or []:
            attr_id = attribute.get("id")
            attr_uuid = attribute.get("uuid")
            if attr_id and attr_uuid:
                remote_attr_uuid_by_local_id[str(attr_id)] = attr_uuid
    for object_id, sync_info in (object_uuid_list or {}).items():
        for attribute in sync_info.get("attributes", []) or []:
            attr_id = attribute.get("attribute_id")
            attr_uuid = attribute.get("uuid")
            if attr_id and attr_uuid:
                remote_attr_uuid_by_local_id[str(attr_id)] = attr_uuid
    for attribute in standalone_attr_uuid_list or []:
        attr_id = attribute.get("attribute_id")
        attr_uuid = attribute.get("uuid")
        if attr_id and attr_uuid:
            remote_attr_uuid_by_local_id[str(attr_id)] = attr_uuid
    event = _refresh_event(misp, event)

    for object in objects:
        object_id = _object_local_id(object)
        source_uuid = (
            remote_uuid_by_local_id.get(str(object_id))
            or object.get("uuid")
            or object.get("source_object_remote_uuid")
        )
        source_object = _event_object_by_uuid(event, source_uuid)
        source_sync_result = _object_sync_result(object_uuid_list, object_id)
        source_remote_id = (
            getattr(source_object, "id", None) if source_object else None
        ) or source_sync_result.get("remote_id")
        if not source_uuid or not source_remote_id:
            continue

        existing_refs = set()
        existing_object_references = getattr(source_object, "ObjectReference", []) if source_object else []
        for existing_ref in existing_object_references or []:
            existing_refs.add((
                getattr(existing_ref, "referenced_uuid", None),
                getattr(existing_ref, "relationship_type", None)
            ))

        for reference in object.get("references", []) or []:
            relationship_type = reference.get("relationship_type")
            if not relationship_type:
                continue

            if reference.get("referenced_type") == "attribute" or reference.get("referenced_attribute_id"):
                referenced_attribute_id = reference.get("referenced_attribute_id")
                referenced_uuid = (
                    remote_attr_uuid_by_local_id.get(str(referenced_attribute_id))
                    or reference.get("referenced_attribute_remote_uuid")
                )
            else:
                referenced_object_id = reference.get("referenced_object_id")
                referenced_uuid = (
                    remote_uuid_by_local_id.get(str(referenced_object_id))
                    or _object_uuid_from_sync_result(object_uuid_list, referenced_object_id)
                    or reference.get("referenced_object_remote_uuid")
                )
            if not referenced_uuid or referenced_uuid == source_uuid:
                continue
            if (referenced_uuid, relationship_type) in existing_refs:
                continue

            try:
                misp_reference = MISPObjectReference()
                misp_reference.object_uuid = source_uuid
                misp_reference.object_id = source_remote_id
                misp_reference.referenced_uuid = referenced_uuid
                misp_reference.relationship_type = relationship_type
                if reference.get("comment"):
                    misp_reference.comment = reference.get("comment")
                res = misp.add_object_reference(misp_reference)
                if isinstance(res, dict) and res.get("errors"):
                    details.append({
                        "name": f"reference:{relationship_type}",
                        "status": "error",
                        "error": str(res.get("errors"))
                    })
                    continue
                existing_refs.add((referenced_uuid, relationship_type))
                details.append({
                    "name": f"reference:{relationship_type}",
                    "status": "success",
                    "error": None
                })
            except Exception as exc:
                details.append({
                    "name": f"reference:{relationship_type}",
                    "status": "error",
                    "error": str(exc)
                })

    return details


def _extract_report_fields(object):
    """Return (title, summary) from a 'report'-template object's attributes.

    Both values may be ``None`` if the corresponding attribute is missing.
    Multiple ``summary`` attributes are joined with two newlines, matching how
    MISP renders an event report (free-text markdown).
    """
    title = None
    summary_parts = []
    for attr in object.get("attributes", []) or []:
        relation = attr.get("object_relation")
        value = attr.get("value")
        if not value:
            continue
        if relation == "title" and title is None:
            title = value
        elif relation == "summary":
            summary_parts.append(value)
    summary = "\n\n".join(summary_parts) if summary_parts else None
    return title, summary


def _sync_report_event_reports(misp, event, objects):
    """Create or update a MISP EventReport for every report-template object.

    Called after the regular object sync so the event already exists on the MISP
    server. The function is best-effort: failures are logged but do not abort
    the surrounding sync, since the objects themselves have already been
    pushed successfully.
    """
    event_id = event.get("id") if event is not None else None
    if not event_id:
        logger.info("Skipping event report sync: no event id available")
        return

    report_objects = [o for o in objects if o.get("template_uuid") == REPORT_TEMPLATE_UUID]
    logger.info(
        "Event report sync: %d report-template object(s) out of %d total for event %s",
        len(report_objects), len(objects), event_id,
    )
    if not report_objects:
        return

    # Re-fetch the event so we see the up-to-date EventReport list (the
    # ``event`` object we received reflects state from before this sync run).
    try:
        fresh = misp.get_event(event_id, pythonify=True)
    except Exception as exc:
        logger.warning("Could not fetch MISP event %s to sync event reports: %s", event_id, exc)
        return
    if isinstance(fresh, dict) and fresh.get("errors"):
        logger.warning("Could not fetch MISP event %s to sync event reports: %s", event_id, fresh.get("errors"))
        return

    existing_by_uuid = {}
    for er in (getattr(fresh, "EventReport", None) or []):
        er_uuid = getattr(er, "uuid", None)
        if er_uuid:
            existing_by_uuid[er_uuid] = er

    for object in report_objects:
        title, summary = _extract_report_fields(object)
        if not title and not summary:
            logger.info("Skipping report object %s: no title and no summary", object.get("id"))
            continue

        target_uuid = str(uuid.uuid5(
            _EVENT_REPORT_NAMESPACE,
            f"flowintel-report-object-{object.get('id', object.get('uuid', ''))}"
        ))
        name = title or f"Report #{object.get('id', '')}"
        content = summary or ""

        if target_uuid in existing_by_uuid:
            er = existing_by_uuid[target_uuid]
            er.name = name
            er.content = content
            try:
                res = misp.update_event_report(er)
                logger.info("Updated MISP event report %s on event %s: %s", target_uuid, event_id, _summarize_misp_result(res))
            except Exception as exc:
                logger.warning("Could not update MISP event report %s: %s", target_uuid, exc)
        else:
            payload = {
                "uuid": target_uuid,
                "event_id": event_id,
                "name": name,
                "content": content,
            }
            try:
                res = misp.add_event_report(event_id, payload)
                logger.info("Created MISP event report %s on event %s: %s", target_uuid, event_id, _summarize_misp_result(res))
            except Exception as exc:
                logger.warning("Could not create MISP event report for object %s: %s", object.get("id"), exc)


def _summarize_misp_result(res):
    """Best-effort short string representation of a PyMISP add/update result."""
    if res is None:
        return "None"
    if isinstance(res, dict):
        if "errors" in res:
            return f"errors={res['errors']!r}"
        return "ok"
    return type(res).__name__


def sync_standalone_attributes(misp, event, standalone_attrs):
    details = []
    standalone_attr_uuid_list = []
    for sa in standalone_attrs:
        try:
            misp_attr = MISPAttribute()
            misp_attr.type = sa["type"]
            misp_attr.value = sa["value"]
            misp_attr.comment = sa.get("comment") or ""
            misp_attr.to_ids = sa.get("ids_flag") or False
            misp_attr.distribution = 5
            misp_attr.disable_correlation = sa.get("disable_correlation") or False
            if sa.get("first_seen"):
                misp_attr.first_seen = sa["first_seen"]
            if sa.get("last_seen"):
                misp_attr.last_seen = sa["last_seen"]

            if sa.get("uuid"):
                # Try to find and update existing attribute
                existing = None
                for ev_attr in event.attributes:
                    if ev_attr.uuid == sa["uuid"]:
                        existing = ev_attr
                        break
                if existing:
                    flag_sa_modif = False
                    if existing.value != sa["value"]:
                        existing.value = sa["value"]
                        flag_sa_modif = True
                    if existing.comment != (sa.get("comment") or ""):
                        existing.comment = sa.get("comment") or ""
                        flag_sa_modif = True
                    if existing.to_ids != (sa.get("ids_flag") or False):
                        existing.to_ids = sa.get("ids_flag") or False
                        flag_sa_modif = True
                    if flag_sa_modif:
                        misp.update_attribute(existing)
                    standalone_attr_uuid_list.append({"attribute_id": sa["id"], "uuid": sa["uuid"]})
                    details.append({"name": f"attr:{sa['type']}", "status": "success", "error": None})
                    continue
            # Create new attribute on event
            res_attr = misp.add_attribute(event.id, misp_attr, pythonify=True)
            if "errors" in res_attr:
                details.append({"name": f"attr:{sa['type']}", "status": "error", "error": str(res_attr.get("errors", ""))})
                continue
            standalone_attr_uuid_list.append({"attribute_id": sa["id"], "uuid": res_attr.uuid})
            details.append({"name": f"attr:{sa['type']}", "status": "success", "error": None})
        except Exception as e:
            details.append({"name": f"attr:{sa.get('type','?')}", "status": "error", "error": str(e)})

    return details, standalone_attr_uuid_list


def handler(instance, case, user, case_model=None, db_session=None, payload=None):
    """
    instance: name, url, description, uuid, connector_id, api_key, identifier

    case: id, uuid, title, description, creation_date, last_modif, status_id, status, completed, owner_org_id
          org_name, org_uuid, recurring_type, deadline, finish_date, tasks, clusters, connectors

    case["tasks"]: id, uuid, title, description, url, notes, creation_date, last_modif, case_id, status_id, status,
                   completed, deadline, finish_date, tags, clusters, connectors

    user: id, first_name, last_name, email, role_id, password_hash, api_key, org_id

    payload: optional dict; conflict follow-ups may pass local ID selectors for targeted syncs
    """
    payload = payload or {}
    if "selected_case_fields" in payload or "selected_tasks" in payload:
        return {"message": "Use the selective case and task exporter for case fields and tasks"}
    selection_keys = {"selected_objects", "selected_object_attributes", "selected_standalone_attrs"} & payload.keys()
    default_info = "Flowintel export" if selection_keys else f"Case: {case['title']}"[:255]
    try:
        event_options = event_creation_options(instance, payload, default_info)
    except ValueError as exc:
        return {"message": str(exc)}
    for selection in selection_keys:
        if selection in payload and not isinstance(payload[selection], list):
            return {"message": "Invalid MISP object or attribute selection"}

    try:
        misp = PyMISP(instance["url"], instance["api_key"], ssl=misp_ssl(), timeout=20)
    except Exception:
        return {"message": "Error connecting to MISP"}
    flag = False
    object_uuid_list = {}
    create_extended = bool(payload and payload.get("create_extended_event"))
    base_event = None
    selected_object_attr_ids = set()
    if payload and isinstance(payload.get("selected_object_attributes"), list):
        selected_object_attr_ids = set(str(i) for i in payload["selected_object_attributes"])

    # Optional filter: only send objects whose id is in selected_objects
    objects = case["objects"]
    if "selected_objects" in payload:
        selected_ids = set(str(i) for i in payload["selected_objects"])
        objects = [o for o in objects if str(o.get("object_id", o.get("id", ""))) in selected_ids]
    elif selection_keys == {"selected_standalone_attrs"}:
        objects = []
    if "selected_object_attributes" in payload:
        filtered_objects = []
        for obj in objects:
            object_attrs = [attr for attr in obj.get("attributes", []) if str(attr.get("id", "")) in selected_object_attr_ids]
            if object_attrs:
                obj_copy = dict(obj)
                obj_copy["attributes"] = object_attrs
                filtered_objects.append(obj_copy)
        objects = filtered_objects

    standalone_attrs = case.get("standalone_attributes", [])
    if "selected_standalone_attrs" in payload:
        selected_sa_ids = set(str(i) for i in payload["selected_standalone_attrs"])
        standalone_attrs = [a for a in standalone_attrs if str(a.get("id", "")) in selected_sa_ids]
    elif selection_keys:
        standalone_attrs = []

    if selection_keys and not objects and not standalone_attrs:
        return {"message": "Select at least one MISP object or attribute to send"}

    details = []
    if create_extended and not instance.get("identifier"):
        return {"message": "Cannot create an extended event without a current MISP event identifier"}

    if "identifier" in instance and instance["identifier"]:
        event = misp.get_event(instance["identifier"], pythonify=True)
        if 'errors' in event:
            if create_extended or payload.get("update_existing_only"):
                return {"message": "Current MISP event not found"}
            flag = True
        elif create_extended:
            base_event = event
            flag = True
        else:
            details, object_uuid_list = all_object_to_misp(misp, event, objects, object_uuid_list, selected_object_attr_ids)

    ## No identifier for this connector or the event doesn't exist anymore
    else: 
        flag = True

    ## Event doesn't exist
    if flag:
        if create_extended and base_event is not None:
            event = create_extended_event(misp, base_event, event_options)
            if isinstance(event, dict):
                return {"message": event.get("message", event.get("errors", "Error creating extended event"))}
        else:
            event = new_event(event_options)
            event = misp.add_event(event, pythonify=True)

        if "errors" in event:
            return {"message": event.get("errors", "Error with MISP event")}

        for object in objects:
            res, object_uuid_list = manage_object_creation(misp, event, object, object_uuid_list)
            if "errors" in res:
                details.append({"name": object.get("name", ""), "status": "error", "error": str(res.get("errors", "creation failed"))})
            else:
                details.append({"name": object.get("name", ""), "status": "success", "error": None})

    if "errors" in event:
        return {"message": event.get("errors", "Error with MISP event")}

    # Mirror any 'report'-template objects as MISP EventReports on the same event.
    try:
        _sync_report_event_reports(misp, event, objects)
    except Exception as exc:
        logger.warning("Could not mirror report objects as MISP event reports: %s", exc)

    # Let the module handle its own DB storage
    if case_model and object_uuid_list:
        case_model.result_misp_object_module(object_uuid_list, instance["id"], case["id"])

    attr_details, standalone_attr_uuid_list = sync_standalone_attributes(misp, event, standalone_attrs)
    details.extend(attr_details)

    if case_model and standalone_attr_uuid_list:
        case_model.result_standalone_attr_module(standalone_attr_uuid_list, instance["id"], case["id"])

    details.extend(sync_object_references(misp, event, objects, object_uuid_list, standalone_attr_uuid_list))

    synced = sum(1 for d in details if d["status"] == "success")
    failed = sum(1 for d in details if d["status"] == "error")
    return {
        "identifier": event.get("uuid"),
        "synced_count": synced,
        "failed_count": failed,
        "details": details
    }

def introspection():
    return module_config
