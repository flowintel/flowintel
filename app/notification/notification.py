from flask import Blueprint, render_template, request
from flask_login import login_required, current_user
from app.alerts import alerts_core as AlertsCore

from app.db_class.db import User

from ..utils.logger import flowintel_log

from . import notification_core as NotifModel

import conf.config_module as ConfigModule

notification_blueprint = Blueprint(
    'notification',
    __name__,
    template_folder='templates',
    static_folder='static'
)


##########
# Render #
##########


@notification_blueprint.route("/", methods=['GET'])
@login_required
def index():
    is_admin = current_user.is_admin()
    # Only public flags belong in a non-admin's template context. The existing
    # template defaults provide empty placeholders for the protected settings.
    alert_config = ConfigModule if is_admin else {
        "CASE_CREATE_ALERT_ENABLED": getattr(ConfigModule, "CASE_CREATE_ALERT_ENABLED", True),
        "WEBHOOK_ENABLED": getattr(ConfigModule, "WEBHOOK_ENABLED", False),
    }
    return render_template(
        "notification/notification.html",
        cfg=alert_config,
        alert_logs=AlertsCore.read_alert_log(50) if is_admin else [],
        case_alerts=AlertsCore.latest_alerts(current_user, limit=50),
    )


@notification_blueprint.route("/get_user_notifications", methods=['GET'])
@login_required
def get_user_notifications():
    """Return notification for current_user"""
    unread_read = request.args.get("unread_read", "true")
    category = request.args.get("category")
    notification_type = request.args.get("notification_type")
    sort = request.args.get("sort", "newest")
    user_notif = NotifModel.get_user_notif(
        current_user,
        unread_read,
        category=category,
        notification_type=notification_type,
        sort=sort
    )
    user_notif_list = list()
    for notif in user_notif:
        user_notif_list.append(notif.to_json())
    return {"notif": user_notif_list}

@notification_blueprint.route("/get_user_notifications_len", methods=['POST'])
@login_required
def get_user_notifications_len():
    """Return notification for current_user"""
    NotifModel.create_notification_deadline(current_user)
    user_notif = NotifModel.get_user_notif(current_user, "true")
    return {"notif": len(user_notif)}


@notification_blueprint.route("/read_notification/<nid>", methods=['POST'])
@login_required
def read_notification(nid):
    """Read Notification"""
    notif = NotifModel.get_notif(nid)
    if notif:
        if notif.user_id != current_user.id:
            flowintel_log("audit", 403, "Read notification denied: not owner", User=current_user.email, NotifId=nid)
            return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403
        was_read = notif.is_read
        if NotifModel.read_notification_core(nid):
            msg = "Notification marked as unread" if was_read else "Notification marked as read"
            return {"message": msg, "toast_class": "success-subtle"}, 200
        return {"message": "Error Notification read", "toast_class": "danger-subtle"}, 400
    return {"message":"Notification not found", "toast_class": "danger-subtle"}, 404

@notification_blueprint.route("/delete/<nid>", methods=['POST'])
@login_required
def delete_notification(nid):
    """Delete Notification"""
    notif = NotifModel.get_notif(nid)
    if notif:
        if notif.user_id != current_user.id:
            flowintel_log("audit", 403, "Delete notification denied: not owner", User=current_user.email, NotifId=nid)
            return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403
        if NotifModel.delete_notification_core(nid):
            return {"message": "Notification deleted", "toast_class": "success-subtle"}, 200
        return {"message": "Error Notification deleted", "toast_class": "danger-subtle"}, 400
    return {"message":"Notification not found", "toast_class": "danger-subtle"}, 404



@notification_blueprint.route("/mark_all_read", methods=['POST'])
@login_required
def mark_all_read():
    if NotifModel.mark_all_read(current_user):
        return {"message": "Notifications all read", "toast_class": "success-subtle"}, 200
    return {"message": "Error Notification all read", "toast_class": "danger-subtle"}, 400


@notification_blueprint.route("/mark_password_reset_notifs_as_read/<uid>", methods=['POST'])
@login_required
def mark_password_reset_notifs_as_read(uid):
    """Mark all password reset notifications for a user as read"""
    if not (current_user.is_admin() or current_user.is_org_admin()):
        flowintel_log("audit", 403, "Mark password reset notifications as read denied: not admin", User=current_user.email, TargetUserId=uid)
        return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403

    user = User.query.get(uid)
    if not user:
        return {"message": "User not found", "toast_class": "danger-subtle"}, 404

    if current_user.is_pure_org_admin() and user.org_id != current_user.org_id:
        flowintel_log("audit", 403, "Mark password reset notifications as read denied: cross-org", User=current_user.email, TargetUserId=uid)
        return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403

    if NotifModel.mark_password_reset_notifications_as_read(uid):
        flowintel_log("audit", 200, "Password reset notifications marked as read", User=user.email, UserId=uid, By=current_user.email)
        return {"message": "Password reset notifications marked as read for all admins", "toast_class": "success-subtle"}, 200
    return {"message": "Error marking password reset notifications as read", "toast_class": "danger-subtle"}, 400
