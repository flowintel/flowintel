import datetime
import logging
import time
import secrets
from urllib.parse import urlparse

from flask import (
    abort,
    Blueprint,
    current_app,
    flash,
    redirect,
    request,
    render_template,
    send_from_directory,
    session,
    url_for,
    )
from flask_login import (
    current_user,
    login_required,
    login_user,
    logout_user,
    user_loaded_from_cookie,
)

from itsdangerous import BadData, URLSafeTimedSerializer
from wtforms.validators import Email, ValidationError

from app.extensions import db, csrf
from app.db_class.db import User, Login_Event
from ..utils.utils import form_to_dict
from ..utils.logger import flowintel_log
from ..notification import notification_core as NotifModel

from .form import LoginForm, EditUserFrom, RequestPasswordResetForm

from . import account_core as AccountModel
from . import settings_core as SettingsModel
from . import entra_core as EntraModel
from . import keycloak_core as KeycloakModel
from . import simplesaml_core as SimpleSamlModel


logger = logging.getLogger()

# Rate limiting
RATE_LIMIT_WINDOW = 300  # 5 minutes
TOKEN_EXPIRY_TIME = 300  # 5 minutes
MAX_RESET_REQUESTS = 3   # Max requests per IP per window
MAX_LOGIN_ATTEMPTS = 5   # Max login per IP per window
URL_SAFE_TOKENS = 32     # Length of URL safe tokens

account_blueprint = Blueprint(
    'account',
    __name__,
    template_folder='templates',
    static_folder='static'
)


def get_client_ip():
    """Get client IP"""
    if request.headers.get('X-Forwarded-For'):
        return request.headers.get('X-Forwarded-For').split(',')[0].strip()
    elif request.headers.get('X-Real-IP'):
        return request.headers.get('X-Real-IP')
    return request.remote_addr


def is_safe_next_url(target):
    """Return True if ``target`` is a safe local redirect target."""
    if not target:
        return False
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc:
        return False
    # Reject protocol-relative URLs like //evil and backslash variants.
    return target.startswith('/') and not target.startswith('//') and not target.startswith('/\\')


def _post_login_redirect(default='/'):
    target = request.args.get('next')
    if is_safe_next_url(target):
        return redirect(target)
    return redirect(default)


def _regenerate_session_id():
    regenerate = getattr(current_app.session_interface, 'regenerate', None)
    if regenerate is not None:
        regenerate(session)


def _start_user_session(user, remember=False):
    """Replace pre-authentication state and any previous remembered identity."""
    session.clear()
    logout_user()
    login_user(user, remember=remember)
    _regenerate_session_id()


@user_loaded_from_cookie.connect
def _rotate_remembered_session(sender, user):
    # Restoring a remembered login is also an authentication transition.
    _regenerate_session_id()


def check_rate_limit(key_prefix, max_attempts, window):
    """Check if the request exceeds rate limit"""
    client_ip = get_client_ip()
    session_key = f"{key_prefix}{client_ip}"
    current_time = time.time()
    
    if session_key not in session:
        session[session_key] = {'attempts': 0, 'first_attempt': current_time}
    
    attempt_data = session[session_key]
    time_passed = current_time - attempt_data['first_attempt']
    
    if time_passed > window:
        session[session_key] = {'attempts': 1, 'first_attempt': current_time}
        return True, 0
    
    if attempt_data['attempts'] >= max_attempts:
        remaining_time = int(window - time_passed)
        return False, remaining_time
    
    session[session_key]['attempts'] += 1
    return True, 0


def create_password_reset_token():
    return secrets.token_urlsafe(URL_SAFE_TOKENS)


def validate_password_reset_token():
    token = session.get('password_reset_token')
    token_time = session.get('password_reset_token_time')
    
    if not token or not token_time:
        return False
    
    if time.time() - token_time > TOKEN_EXPIRY_TIME:
        session.pop('password_reset_token', None)
        session.pop('password_reset_token_time', None)
        return False
    
    return True



@account_blueprint.route("/settings", methods=["GET"])
@login_required
def settings():
    """Settings page of the current user"""
    return render_template("account/settings.html", settings=SettingsModel.get_settings(current_user))


@account_blueprint.route("/settings/reset", methods=["POST"])
@login_required
def reset_settings():
    """Put every setting of the current user back to its default value"""
    settings, error = SettingsModel.update_settings(current_user, dict(SettingsModel.DEFAULTS))
    if error:
        return {"message": error, "toast_class": "warning-subtle"}, 400
    return {"message": "Settings reset", "toast_class": "success-subtle", "settings": settings.to_json()}, 200


@account_blueprint.route("/settings", methods=["POST"])
@login_required
def update_settings():
    """Save one or more settings of the current user, e.g. {"theme": "dark"}"""
    settings, error = SettingsModel.update_settings(current_user, request.get_json(silent=True))
    if error:
        return {"message": error, "toast_class": "warning-subtle"}, 400
    return {"message": "Settings saved", "toast_class": "success-subtle", "settings": settings.to_json()}, 200


@account_blueprint.route("/")
@login_required
def index():
    from ..admin import admin_core as AdminModel
    
    org = AdminModel.get_org(current_user.org_id) if current_user.org_id else None    
    role = AdminModel.get_role(current_user.role_id) if current_user.role_id else None
    
    return render_template("account/account_index.html", user=current_user, org=org, role=role)


@account_blueprint.route("/edit", methods=['GET', 'POST'])
@login_required
def edit_user():
    """Edit the user"""
    form = EditUserFrom()

    if form.validate_on_submit():
        form_dict = form_to_dict(form)
        is_sso = current_user.auth_provider != 'local'
        # Only include password if change_password is checked, and never for SSO accounts
        if not form.change_password.data or is_sso:
            form_dict.pop('password', None)
            form_dict.pop('password2', None)
        flowintel_log("audit", 200, "User edited", User=current_user.email, UserId=current_user.id)
        form_dict.pop('current_password', None)
        password_changed = bool(form_dict.get('password'))
        AccountModel.edit_user_core(form_dict, current_user.id, is_sso=is_sso)
        if password_changed:
            _start_user_session(current_user._get_current_object())
        return redirect("/account")
    else:
        form.first_name.data = current_user.first_name
        form.last_name.data = current_user.last_name
        form.nickname.data = current_user.nickname
        form.email.data = current_user.email
        form.matrix_id.data = current_user.matrix_id

    return render_template("account/edit_user.html", form=form, is_sso=(current_user.auth_provider != 'local'))


@account_blueprint.route("/change_api_key", methods=['POST'])
@login_required
def change_api_key():
    """Change the api key of the user"""
    api_key = AccountModel.change_api_key(current_user)
    if api_key:
        flowintel_log("audit", 200, "API key changed", User=current_user.email, UserId=current_user.id)
        return {"message": "API key changed", "toast_class": "success-subtle", "api_key": api_key}, 200
    return {"message": "Something went wrong", "toast_class": "warning-subtle"}, 400


@account_blueprint.route('/login', methods=['GET', 'POST'])
def login():
    """Log in an existing user."""
    if current_user.is_authenticated:
        return _post_login_redirect()

    form = LoginForm()
    show_reset_link = False
    
    if form.validate_on_submit():
        # Check rate limit for login attempts
        is_allowed, remaining_time = check_rate_limit('login_attempts_', MAX_LOGIN_ATTEMPTS, RATE_LIMIT_WINDOW)
        
        if not is_allowed:
            flowintel_log("audit", 429, "Rate limit exceeded for login", IP=get_client_ip())
            flash(f'Too many login attempts. Please try again in {remaining_time} seconds.', 'error')
            return render_template('account/login.html', form=form, show_reset_link=False)
        
        email = (form.email.data or '').strip().lower()
        try:
            form.email.data = email
            Email()(form, form.email)
        except ValidationError:
            flash('Invalid email or password.', 'error')
            flowintel_log("audit", 401, "Failed login attempt - Invalid email format", Email=email)
            token = create_password_reset_token()
            session['password_reset_token'] = token
            session['password_reset_token_time'] = time.time()
            session['failed_login_email'] = email  # Store for pre-filling
            show_reset_link = True
        else:
            user = User.query.filter_by(email=email).first()
            if user is not None and user.password_hash is not None and \
                    user.verify_password(form.password.data):
                remember = form.remember_me.data
                _start_user_session(user, remember)
                now = datetime.datetime.now(tz=datetime.timezone.utc)
                user.last_login = now
                db.session.add(Login_Event(user_id=user.id, login_date=now))
                try:
                    db.session.commit()
                except Exception as exc:
                    db.session.rollback()
                    flowintel_log("audit", 500, f"Login event persistence failed: {exc}", Email=form.email.data)
                flowintel_log("audit", 200, "Successful login", Email=form.email.data)
                flash('You are now logged in. Welcome back!', 'success')
                return _post_login_redirect()
            else:
                flash('Invalid email or password.', 'error')
                flowintel_log("audit", 401, "Failed login attempt - Invalid credentials", Email=email)
                # Generate token for password reset access
                token = create_password_reset_token()
                session['password_reset_token'] = token
                session['password_reset_token_time'] = time.time()
                session['failed_login_email'] = email  # Store for pre-filling
                show_reset_link = True
                
                logger.warning("Failed login attempt for email: %r from IP: %s", email, get_client_ip())
    
    return render_template('account/login.html', form=form, show_reset_link=show_reset_link)


@account_blueprint.route('/request_password_reset', methods=['GET', 'POST'])
def request_password_reset():
    """Request password reset from an administrator"""
    # Security check: Validate token from failed login
    if not validate_password_reset_token():
        flowintel_log("audit", 403, "Unauthorized access to password reset page", IP=get_client_ip())
        flash('Access denied. Please attempt to login first.', 'error')
        return redirect(url_for('account.login'))
    
    form = RequestPasswordResetForm()
    if request.method == 'GET' and 'failed_login_email' in session:
        form.email.data = session.get('failed_login_email')
    
    if form.validate_on_submit():
        # Check rate limit for password reset requests
        is_allowed, remaining_time = check_rate_limit('reset_attempts_', MAX_RESET_REQUESTS, RATE_LIMIT_WINDOW)
        
        if not is_allowed:
            flowintel_log("audit", 429, "Rate limit exceeded for password reset", IP=get_client_ip())
            flash(f'Too many password reset requests. Please try again in {remaining_time} seconds.', 'error')
            return render_template('account/request_password_reset.html', form=form)
        
        email = (form.email.data or '').strip().lower()
        user = User.query.filter_by(email=email).first()
        
        if user:
            # SSO-managed accounts cannot reset their password here
            if user.auth_provider != 'local':
                flowintel_log("audit", 400, "Password reset blocked for SSO user", Email=email, IP=get_client_ip())
                flash('This account uses single sign-on (SSO) for authentication. Password management is handled by your organisation.', 'warning')
                session.pop('password_reset_token', None)
                session.pop('password_reset_token_time', None)
                session.pop('failed_login_email', None)
                return redirect(url_for('account.login'))
            flowintel_log("audit", 200, "Password reset requested", User=email, UserId=user.id, IP=get_client_ip())
            
            NotifModel.create_notification_for_admins(
                message=f"Password reset requested for user {email}",
                html_icon="fa-solid fa-key",
                user_id_for_redirect=user.id,
                org_id=user.org_id
            )
        else:
            flowintel_log("audit", 200, "Password reset requested for non-existent user", Email=email, IP=get_client_ip())
        
        # Clear the token after use
        session.pop('password_reset_token', None)
        session.pop('password_reset_token_time', None)
        session.pop('failed_login_email', None)
        
        flash('If an account exists for this email, an administrator will review your request.', 'info')
        return redirect(url_for('account.login'))
    
    return render_template('account/request_password_reset.html', form=form)


@account_blueprint.route('/entra/login')
def entra_login():
    """Redirect user to Microsoft Entra ID for authentication."""
    if not current_app.config.get('ENTRA_ID_ENABLED'):
        abort(404)

    if current_user.is_authenticated:
        return _post_login_redirect()

    state = secrets.token_urlsafe(16)
    session['entra_state'] = state
    redirect_uri = current_app.config.get('ENTRA_REDIRECT_URL') or url_for('account.entra_callback', _external=True)
    auth_url = EntraModel.get_auth_url(redirect_uri, state=state)
    return redirect(auth_url)


@account_blueprint.route('/entra/callback')
def entra_callback():
    """Handle the OAuth2 redirect from Microsoft Entra ID."""
    if not current_app.config.get('ENTRA_ID_ENABLED'):
        abort(404)

    # CSRF state check
    if request.args.get('state') != session.pop('entra_state', None):
        flash('Authentication failed: state mismatch.', 'error')
        flowintel_log("audit", 403, "Entra ID login failed - state mismatch", IP=get_client_ip())
        return redirect(url_for('account.login'))

    if 'error' in request.args:
        error_desc = str(request.args.get('error_description', request.args.get('error', 'unknown error')))[:200]
        flash(f'Microsoft authentication error: {error_desc}', 'error')
        flowintel_log("audit", 401, "Entra ID login error", Error=request.args.get('error'), IP=get_client_ip())
        return redirect(url_for('account.login'))

    code = request.args.get('code')
    if not code:
        flash('Authentication failed: no authorization code received.', 'error')
        return redirect(url_for('account.login'))

    redirect_uri = current_app.config.get('ENTRA_REDIRECT_URL') or url_for('account.entra_callback', _external=True)
    result = EntraModel.acquire_token_by_code(code, redirect_uri)

    if 'error' in result:
        error_desc = str(result.get('error_description', result.get('error', 'unknown error')))[:200]
        flash(f'Microsoft authentication error: {error_desc}', 'error')
        flowintel_log("audit", 401, "Entra ID token exchange failed", Error=result.get('error'), IP=get_client_ip())
        return redirect(url_for('account.login'))

    user, error = EntraModel.get_or_create_sso_user(
        result.get('id_token_claims', {}),
        result.get('access_token'),
    )

    if not user:
        flash(f'Access denied: {error}', 'error')
        flowintel_log("audit", 403, "Entra ID login denied", Reason=error, IP=get_client_ip())
        return redirect(url_for('account.login'))

    _start_user_session(user)
    flowintel_log("audit", 200, "Entra ID login successful", Email=user.email)
    flash('Logged in via Microsoft Entra ID.', 'success')
    return _post_login_redirect()


@account_blueprint.route('/keycloak/login')
def keycloak_login():
    """Redirect user to Keycloak for authentication."""
    if not current_app.config.get('KEYCLOAK_ENABLED'):
        abort(404)

    s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    state = s.dumps('keycloak-login')
    redirect_uri = current_app.config.get('KEYCLOAK_REDIRECT_URL') or url_for('account.keycloak_callback', _external=True)
    auth_url = KeycloakModel.get_auth_url(redirect_uri, state=state)
    return redirect(auth_url)


@account_blueprint.route('/keycloak/callback')
def keycloak_callback():
    """Handle the OAuth2 redirect from Keycloak."""
    if not current_app.config.get('KEYCLOAK_ENABLED'):
        abort(404)

    s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    try:
        s.loads(request.args.get('state', ''), max_age=600)
    except BadData:
        flash('Authentication failed: invalid or expired state.', 'error')
        flowintel_log("audit", 403, "Keycloak login failed - state mismatch", IP=get_client_ip())
        return redirect(url_for('account.login'))

    if 'error' in request.args:
        error_desc = str(request.args.get('error_description', request.args.get('error', 'unknown error')))[:200]
        flash(f'Keycloak authentication error: {error_desc}', 'error')
        flowintel_log("audit", 401, "Keycloak login error", Error=request.args.get('error'), IP=get_client_ip())
        return redirect(url_for('account.login'))

    code = request.args.get('code')
    if not code:
        flash('Authentication failed: no authorization code received.', 'error')
        return redirect(url_for('account.login'))

    redirect_uri = current_app.config.get('KEYCLOAK_REDIRECT_URL') or url_for('account.keycloak_callback', _external=True)
    result = KeycloakModel.exchange_code(code, redirect_uri)

    if 'error' in result:
        error_desc = str(result.get('error_description', result.get('error', 'unknown error')))[:200]
        flash(f'Keycloak authentication error: {error_desc}', 'error')
        flowintel_log("audit", 401, "Keycloak token exchange failed", Error=result.get('error'), IP=get_client_ip())
        return redirect(url_for('account.login'))

    user, error = KeycloakModel.get_or_create_sso_user(result)

    if not user:
        flash(f'Access denied: {error}', 'error')
        flowintel_log("audit", 403, "Keycloak login denied", Reason=error, IP=get_client_ip())
        return redirect(url_for('account.login'))

    _start_user_session(user)
    flowintel_log("audit", 200, "Keycloak login successful", Email=user.email)
    flash('Logged in via Keycloak.', 'success')
    next_url = request.args.get('next') or '/'
    if urlparse(next_url).netloc or urlparse(next_url).scheme:
        next_url = '/'
    return redirect(next_url)


@account_blueprint.route('/simplesaml/login')
def simplesaml_login():
    """Redirect user to SimpleSAMLphp IdP for authentication."""
    if not current_app.config.get('SIMPLESAML_ENABLED'):
        abort(404)

    # RelayState carries a signed token so we can validate the callback origin
    serializer = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])

    next_url = request.args.get('next') or '/'
    parsed = urlparse(next_url)
    if parsed.scheme or parsed.netloc or not next_url.startswith('/'):
        next_url = '/'

    relay_state = serializer.dumps({'next': next_url})

    try:
        auth = SimpleSamlModel._init_saml_auth(request)
    except RuntimeError as exc:
        flash('SAML is misconfigured. Please contact an administrator.', 'error')
        flowintel_log(
            "audit", 500, "SimpleSAML misconfiguration",
            Reason=str(exc), IP=get_client_ip(),
        )
        return redirect(url_for('account.login'))
    
    auth_url = auth.login(return_to=relay_state)
    session['AuthNRequestID'] = auth.get_last_request_id()

    return redirect(auth_url)


@csrf.exempt # Because the POST is sent by the IDP and cannot include the Flask csrf token in principle
@account_blueprint.route('/simplesaml/callback', methods=['POST'])
def simplesaml_callback():
    """Handle the SAML2 POST assertion from SimpleSAMLphp using python3-saml."""
    if not current_app.config.get('SIMPLESAML_ENABLED'):
        abort(404)

    relay_state = request.form.get('RelayState', '')

    if request.method != 'POST':
        flash('Authentication failed: invalid ACS method.', 'error')
        flowintel_log("audit", 405, "SimpleSAML ACS invalid method", IP=get_client_ip())
        return redirect(url_for('account.login'))

    if not relay_state:
        flash('Authentication failed: missing relay state.', 'error')
        flowintel_log("audit", 400, "SimpleSAML missing RelayState", IP=get_client_ip())
        return redirect(url_for('account.login'))

    serializer = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    try:
        state_data = serializer.loads(relay_state, max_age=600)
    except BadData:
        flash('Authentication failed: invalid or expired state.', 'error')
        flowintel_log("audit", 403, "SimpleSAML login failed - RelayState mismatch", IP=get_client_ip())
        return redirect(url_for('account.login'))

    # The SAML assertion is in the POST body
    saml_response = request.form.get('SAMLResponse')
    if not saml_response:
        flash('Authentication failed: no SAML response received.', 'error')
        flowintel_log("audit", 400, "SimpleSAML missing SAMLResponse", IP=get_client_ip())
        return redirect(url_for('account.login'))

    try:
        auth = SimpleSamlModel._init_saml_auth(request)
    except RuntimeError as exc:
        flash('SAML is misconfigured. Please contact an administrator.', 'error')
        flowintel_log(
            "audit", 500, "SimpleSAML misconfiguration",
            Reason=str(exc), IP=get_client_ip(),
        )
        return redirect(url_for('account.login'))
    
    try:
        request_id = session.get('AuthNRequestID')
        auth.process_response(request_id=request_id)
        errors = auth.get_errors()
    except Exception as exc:
        flash('Authentication failed: invalid SAML response.', 'error')
        flowintel_log(
            "audit",
            400,
            "SimpleSAML ACS exception",
            Reason=str(exc),
            IP=get_client_ip(),
        )
        return redirect(url_for('account.login'))

    if errors:
        flash('Authentication failed: SAML response validation failed.', 'error')
        flowintel_log(
            "audit",
            403,
            "SimpleSAML ACS validation failed",
            Errors="; ".join(errors),
            Reason=auth.get_last_error_reason(),
            IP=get_client_ip(),
        )
        return redirect(url_for('account.login'))

    if not auth.is_authenticated():
        flash('Authentication failed: SAML authentication was not accepted.', 'error')
        flowintel_log("audit", 403, "SimpleSAML not authenticated", IP=get_client_ip())
        return redirect(url_for('account.login'))

    session.pop('AuthNRequestID', None)

    user, error = SimpleSamlModel.get_or_create_sso_user(auth)

    if not user:
        flash(f'Access denied: {error}', 'error')
        flowintel_log("audit", 403, "SimpleSAML login denied", Reason=error, IP=get_client_ip())
        return redirect(url_for('account.login'))

    _start_user_session(user)
    flowintel_log("audit", 200, "SimpleSAML login successful", Email=user.email)

    flash('Logged in via SimpleSAML.', 'success')

    next_url = state_data.get('next', '/')
    parsed = urlparse(next_url)
    if parsed.scheme or parsed.netloc or not next_url.startswith('/'):
        next_url = '/'

    return redirect(next_url)


@account_blueprint.route('/saml/metadata')
def simplesaml_metadata():
    """Expose SP SAML2 metadata for IdP registration."""
    if not current_app.config.get('SIMPLESAML_ENABLED'):
        abort(404)
    
    metadata_dir = current_app.config["SIMPLESAML_PYTHON3_SAML_PATH"]
    metadata_file = current_app.config["SIMPLESAML_METADATA_FILE"]
    return send_from_directory(
        metadata_dir,
        metadata_file,
        mimetype="application/samlmetadata+xml",
    )


@account_blueprint.route('/logout', methods=['POST'])
@login_required
def logout():
    user_email = current_user.email
    flowintel_log("audit", 200, "User logout", Email=user_email)
    # Clear the session first: logout_user() leaves a flag in it telling Flask-Login to
    # delete the "remember me" cookie, which session.clear() afterwards would wipe out
    session.clear()
    logout_user()
    flash('You have been logged out.', 'info')
    return redirect(url_for('account.login'))


@account_blueprint.route("/user_card/<int:uid>", methods=['GET'])
@login_required
def user_card(uid):
    """Details shown when hovering a user chip"""
    card = AccountModel.get_user_card(uid, current_user)
    if not card:
        return {"message": "User not found", "toast_class": "warning-subtle"}, 404
    return card, 200
