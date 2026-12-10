import hashlib
import hmac
import time

from app.errors import MeetingError

COOKIE = "meeting_session"


def access_secret(settings):
    secret = settings.app_access_code.get_secret_value()
    if settings.hosted and len(secret) < 16:
        raise MeetingError("access_not_configured", "Код доступа приложения не настроен. Обратитесь к владельцу", 503)
    return secret


def new_session(secret):
    expiry = str(int(time.time()) + 12 * 3600)
    signature = hmac.new(secret.encode(), ("session:" + expiry).encode(), hashlib.sha256).hexdigest()
    return expiry + "." + signature


def authorized(settings, value):
    if not settings.hosted:
        return True
    secret = access_secret(settings)
    try:
        expiry, signature = (value or "").split(".")
        expected = hmac.new(secret.encode(), ("session:" + expiry).encode(), hashlib.sha256).hexdigest()
        return int(expiry) > time.time() and hmac.compare_digest(signature, expected)
    except (ValueError, TypeError):
        return False
