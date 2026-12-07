from flask import Blueprint, render_template, request, Response
from flask_login import login_required, current_user
from app.db_class.db import Case, Task, File, Case_Misp_Object, Misp_Attribute, Calendar_Event
from app.extensions import db
from app.decorators import editor_required
from ..case.common_core import get_present_in_case

from . import calendar_core as CalendarModel

calendar_blueprint = Blueprint(
    'calendar',
    __name__,
    template_folder='templates',
    static_folder='static'
)


@calendar_blueprint.route("/", methods=['GET'])
@login_required
def calendar():
    """Calendar view"""
    return render_template("calendar/calendar.html")


def _event_json(event):
    data = event.to_json()
    data['can_edit'] = event.user_id == current_user.id and not current_user.read_only()
    return data


@calendar_blueprint.route('/events', methods=['GET'])
@login_required
def get_events():
    try:
        events = CalendarModel.get_manual_events(request.args.get('start'), request.args.get('end'), current_user)
    except ValueError as exc:
        return {'message': str(exc)}, 400
    return {'events': [_event_json(event) for event in events]}


@calendar_blueprint.route('/events', methods=['POST'])
@login_required
@editor_required
def create_event():
    try:
        event = CalendarModel.create_manual_event(request.get_json(silent=True), current_user)
    except ValueError as exc:
        return {'message': str(exc)}, 400
    return {'event': _event_json(event)}, 201


@calendar_blueprint.route('/events/<int:event_id>', methods=['PUT', 'DELETE'])
@login_required
@editor_required
def update_event(event_id):
    event = Calendar_Event.query.filter_by(id=event_id, user_id=current_user.id).first()
    if event is None:
        return {'message': 'Event not found'}, 404
    if request.method == 'DELETE':
        db.session.delete(event)
        db.session.commit()
        return {'message': 'Event deleted'}
    try:
        values = CalendarModel.validate_manual_event(request.get_json(silent=True), current_user)
    except ValueError as exc:
        return {'message': str(exc)}, 400
    for name, value in values.items():
        setattr(event, name, value)
    db.session.commit()
    return {'event': _event_json(event)}


@calendar_blueprint.route('/download_event_ics/<int:event_id>', methods=['GET'])
@login_required
def download_event_ics(event_id):
    event = CalendarModel.manual_events_for_user(current_user).filter_by(id=event_id).first()
    if event is None:
        return {'message': 'Event not found'}, 404
    response = Response(CalendarModel.generate_ics_for_manual_event(event), mimetype='text/calendar')
    response.headers['Content-Disposition'] = f'attachment; filename=event_{event_id}.ics'
    return response


@calendar_blueprint.route("/get_task_month", methods=['GET'])
@login_required
def get_task_month():
    """Calendar info"""
    date_month = request.args.get("date")
    flag_dead_creation = request.args.get("dead_creation")
    assigned_only = request.args.get("assigned_only", "false").lower() == "true"
    if not date_month or not flag_dead_creation:
        return {"message": "Missing date or dead_creation parameter"}, 400

    try:
        tasks_month = CalendarModel.get_task_month_core(
            date_month,
            flag_dead_creation,
            current_user,
            assigned_only=assigned_only,
        )
    except ValueError:
        return {"message": "Invalid date format"}, 400

    tasks_list = [task.to_json() for task in tasks_month]
    return {"tasks": tasks_list}


@calendar_blueprint.route("/get_task_month_light", methods=['GET'])
@login_required
def get_task_month_light():
    """Month grid: at most per_day tasks per day (light JSON) + how many are left per day"""
    date_month = request.args.get("date")
    flag_dead_creation = request.args.get("dead_creation")
    assigned_only = request.args.get("assigned_only", "false").lower() == "true"
    per_day = max(1, min(request.args.get("per_day", 10, type=int), 100))
    if not date_month or not flag_dead_creation:
        return {"message": "Missing date or dead_creation parameter"}, 400
    try:
        return CalendarModel.get_task_month_light(date_month, flag_dead_creation, current_user,
                                                  assigned_only=assigned_only, per_day=per_day)
    except ValueError:
        return {"message": "Invalid date format"}, 400


@calendar_blueprint.route("/get_task_day", methods=['GET'])
@login_required
def get_task_day():
    """The rest of one day's tasks (after the first `offset`), light JSON"""
    date_day = request.args.get("date")
    flag_dead_creation = request.args.get("dead_creation")
    assigned_only = request.args.get("assigned_only", "false").lower() == "true"
    offset = request.args.get("offset", 0, type=int)
    if not date_day or not flag_dead_creation:
        return {"message": "Missing date or dead_creation parameter"}, 400
    try:
        tasks = CalendarModel.get_task_day_light(date_day, flag_dead_creation, current_user,
                                                 assigned_only=assigned_only, offset=offset)
    except ValueError:
        return {"message": "Invalid date format"}, 400
    return {"tasks": tasks}


@calendar_blueprint.route("/get_task/<int:task_id>", methods=['GET'])
@login_required
def get_task(task_id):
    """Full task, for the detail modal (only tasks the user can see)"""
    task = CalendarModel.get_task_core(task_id, current_user)
    if not task:
        return {"message": "Task not found"}, 404
    return task.to_json()


@calendar_blueprint.route("/get_case_month", methods=['GET'])
@login_required
def get_case_month():
    """Calendar info"""
    date_month = request.args.get("date")
    flag_dead_creation = request.args.get("dead_creation")
    if not date_month or not flag_dead_creation:
        return {"message": "Missing date or dead_creation parameter"}, 400

    try:
        cases_month = CalendarModel.get_case_month_core(date_month, flag_dead_creation, current_user)
    except ValueError:
        return {"message": "Invalid date format"}, 400

    cases_list = []
    for case in cases_month:
        case_json = case.to_json(current_user)

        # Add extra case metrics for calendar modal details.
        case_json["nb_objects"] = Case_Misp_Object.query.filter_by(case_id=case.id).count()
        case_json["nb_standalone_attrs"] = Misp_Attribute.query.filter_by(case_id=case.id, case_misp_object_id=None).count()
        case_json["nb_connectors"] = len(case_json.get("connectors", []))

        case_json["nb_case_files"] = File.query.filter_by(case_id=case.id).filter(File.is_listed).count()
        task_ids = [task.id for task in case.tasks.all()]
        case_json["nb_task_files"] = File.query.filter(File.task_id.in_(task_ids), File.is_listed).count() if task_ids else 0
        case_json["nb_files"] = case_json["nb_case_files"] + case_json["nb_task_files"]

        cases_list.append(case_json)
    return {"cases": cases_list}


@calendar_blueprint.route("/download_case_ics/<int:case_id>", methods=['GET'])
@login_required
def download_case_ics(case_id):
    """Download ICS file for a case"""
    case = Case.query.get(case_id)
    if not case:
        return {"message": "Case not found"}, 404
    if case.is_private and not current_user.is_admin() and not get_present_in_case(case.id, current_user):
        return {"message": "Access denied"}, 403

    ics_content = CalendarModel.generate_ics_for_case(case, request.host_url)

    response = Response(ics_content, mimetype='text/calendar')
    response.headers['Content-Disposition'] = f'attachment; filename=case_{case_id}.ics'
    return response


@calendar_blueprint.route("/download_task_ics/<int:task_id>", methods=['GET'])
@login_required
def download_task_ics(task_id):
    """Download ICS file for a task"""
    task = Task.query.get(task_id)
    if not task:
        return {"message": "Task not found"}, 404
    case = Case.query.get(task.case_id)
    if case and case.is_private and not current_user.is_admin() and not get_present_in_case(case.id, current_user):
        return {"message": "Access denied"}, 403

    ics_content = CalendarModel.generate_ics_for_task(task, request.host_url)

    response = Response(ics_content, mimetype='text/calendar')
    response.headers['Content-Disposition'] = f'attachment; filename=task_{task_id}.ics'
    return response


@calendar_blueprint.route("/calendar_feed", methods=['GET'])
@login_required
def calendar_feed():
    """Generate a complete calendar feed (ICS) for the current user"""
    cases_list = CalendarModel.get_all_cases_for_user(current_user)
    tasks_list = CalendarModel.get_all_tasks_for_user(current_user)

    ics_content = CalendarModel.generate_full_calendar_feed(
        cases_list, tasks_list, request.host_url, CalendarModel.manual_events_for_user(current_user).all()
    )

    response = Response(ics_content, mimetype='text/calendar')
    response.headers['Content-Disposition'] = 'attachment; filename=flowintel_calendar.ics'
    return response
