from datetime import datetime, timedelta, timezone
from dateutil import relativedelta
import schedule
import time

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app import create_app
from app.case.note_image_core import reap_expired_note_image_drafts
from app.extensions import db
from app.db_class.db import Case, Notification, Recurring_Notification, User


app = create_app()

REMINDER_ICON = "fa-solid fa-clock"

def create_notification(case, message, html_icon):
    from app.case.common_core import can_view_case

    stmt = select(Recurring_Notification).where(Recurring_Notification.case_id == case.id)
    recur_notif = db.session.scalars(stmt).all()

    for r_n in recur_notif:
        recipient = db.session.get(User, r_n.user_id)
        if not can_view_case(case, recipient):
            continue
        notif = Notification(
            message=message,
            is_read=False,
            user_id=r_n.user_id,
            case_id=str(case.id),
            creation_date=datetime.now(tz=timezone.utc),
            html_icon=html_icon,
            category="deadline",
            notification_type="reminder"
        )
        db.session.add(notif)

def job():
    with app.app_context():
        try:
            # Enter app context so db.session is available.
            # The job runs as one DB transaction unless an exception triggers rollback.
            today = datetime.today()
            print(f"[+] {today.strftime('%Y-%m-%d %H:%M')}")
            cp = 0
            stmt = select(Case)
            for case in db.session.scalars(stmt):
                if not case.completed and case.recurring_type:
                    if case.recurring_type == "once" and case.recurring_date.date() == today.date():
                        create_notification(case, f"Unique reminder for '{case.id}-{case.title}'", REMINDER_ICON)
                        case.recurring_type = None
                        case.recurring_date = None
                        cp += 1
                    elif case.recurring_type == "daily":
                        create_notification(case, f"Daily reminder for '{case.id}-{case.title}'", REMINDER_ICON)
                        case.recurring_date = datetime.today() + timedelta(days=1)
                        cp += 1
                    elif case.recurring_type == "weekly" and case.recurring_date.date() == today.date():
                        create_notification(case, f"Weekly reminder for '{case.id}-{case.title}'", REMINDER_ICON)
                        case.recurring_date = case.recurring_date + timedelta(days=7)
                        cp += 1
                    elif case.recurring_type == "monthly" and case.recurring_date.date() == today.date():
                        create_notification(case, f"Monthly reminder for '{case.id}-{case.title}'", REMINDER_ICON)
                        case.recurring_date = case.recurring_date + relativedelta.relativedelta(months=1)
                        cp += 1
            db.session.commit()
            print(f"[+] Finished. {cp} new notifications")
        except Exception as e:
            # Roll back uncommitted changes for the current job transaction.
            db.session.rollback()
            print(f"[!] Error while processing recurring notifications: {type(e).__name__}: {e}")
            raise

def reap_note_image_drafts():
    with app.app_context():
        try:
            reap_expired_note_image_drafts()
        except (OSError, SQLAlchemyError):
            db.session.rollback()
            app.logger.exception('Could not clean up unused note images')


print("[+] Started...")
schedule.every().day.at("03:00").do(job)
schedule.every(15).minutes.do(reap_note_image_drafts)
reap_note_image_drafts()

while True:
    schedule.run_pending()
    time.sleep(1)
