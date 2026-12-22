import os
import sys
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env')

SECRET_KEY = os.environ['SECRET_KEY']
DEBUG = os.environ.get('DEBUG', 'False') == 'True'

ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

AUTH_USER_MODEL = "accounts.User"
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'assets',
    'accounts',
    'custody',
    'integrity',
    'operations',
    'core',
    'pwa',
]

PWA_APP_NAME = "SnapBox"
PWA_APP_DISPLAY = "standalone"
PWA_APP_START_URL = "/"
PWA_APP_ICONS = [
    {"src": "/static/img/icon-160.png", "sizes": "160x160"},
    {"src": "/static/img/icon-192.png", "sizes": "192x192"},
    {"src": "/static/img/icon-512.png", "sizes": "512x512"},
]
PWA_APP_ICONS_APPLE = [{"src": "/static/img/icon-160.png", "sizes": "160x160"}]
PWA_SERVICE_WORKER_PATH = BASE_DIR / "config/static/js/serviceworker.js"
PWA_APP_DESCRIPTION = "SnapBox Asset Registry And Inventory Management"
PWA_APP_SCREENSHOTS = [
    {
        "src": "/static/img/screenshot-wide.png",
        "sizes": "1280x720",
        "type": "image/png",
        "form_factor": "wide",       # desktop
    },
    {
        "src": "/static/img/screenshot-mobile.png",
        "sizes": "390x844",
        "type": "image/png",
        # no form_factor = mobile
    },
]

EXEMPT_URLS = ["/login/", "/offline/", "/manifest.json", "/serviceworker.js"]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'core.middleware.ClientShellMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'accounts.middleware.TrackUserPresenceMiddleware',
    'config.middleware.SnapBoxLoginRequiredMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / "config" / "templates"],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                "core.menu.menu_sections",
                "core.context_processors.notifications_context",
                "core.context_processors.menu_context",
                "core.context_processors.nav_badges_context",
                "core.context_processors.client_shell_context",
                "accounts.context_processors.admin_session_context",
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'


# Database
# https://docs.djangoproject.com/en/6.1/ref/settings/#databases

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ['DB_NAME'],
        'USER': os.environ['DB_USER'],
        'PASSWORD': os.environ['DB_PASSWORD'],
        'HOST': os.environ.get('DB_HOST', 'localhost'),
        'PORT': os.environ.get('DB_PORT', '5432'),
    }
}

LOGIN_URL = "accounts:login"          # where @login_required sends logged-out users
LOGIN_REDIRECT_URL = "core:home"      # where to go after a successful login
LOGOUT_REDIRECT_URL = "accounts:login"

DEFAULT_FROM_EMAIL = os.getenv(
    "DEFAULT_FROM_EMAIL", os.getenv("EMAIL_HOST_USER", "") or "webmaster@localhost"
)

# Bot protection (Cloudflare Turnstile optional; leave blank to run honeypot-only)
TURNSTILE_SITE_KEY = os.getenv("TURNSTILE_SITE_KEY", "").strip()
TURNSTILE_SECRET_KEY = os.getenv("TURNSTILE_SECRET_KEY", "").strip()
TURNSTILE_VERIFY_URL = os.getenv(
    "TURNSTILE_VERIFY_URL",
    "https://challenges.cloudflare.com/turnstile/v0/siteverify",
).strip()

# Global soft email budget protecting SES quota across all accounts/networks
EMAIL_GLOBAL_WINDOW_MAX = int(os.getenv("EMAIL_GLOBAL_WINDOW_MAX", "200"))
EMAIL_GLOBAL_WINDOW_SECONDS = int(os.getenv("EMAIL_GLOBAL_WINDOW_SECONDS", "900"))

AUTHENTICATION_BACKENDS = [
    'accounts.backends.SnapBoxAuthBackend',
]

# Password validation
# https://docs.djangoproject.com/en/6.1/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
    {
        'NAME': 'accounts.validators.SnapBoxPasswordValidator',
        'OPTIONS': {
            'min_length': 8,
            'max_length': 128,
        },
    },
]


# Internationalization
# https://docs.djangoproject.com/en/6.1/topics/i18n/

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'Asia/Manila'

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.1/howto/static-files/

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / "config" / "static"]



# Email
# https://docs.djangoproject.com/en/6.1/topics/email/#topic-email-configuration

MAILERS = {
    'default': {
        'BACKEND': os.getenv(
            "MAILER_BACKEND",
            "django.core.mail.backends.console.EmailBackend" if DEBUG
            else "django.core.mail.backends.smtp.EmailBackend",
        ),
        'OPTIONS': {},
    },
}

if MAILERS['default']['BACKEND'] == 'django.core.mail.backends.smtp.EmailBackend':
    MAILERS['default']['OPTIONS'] = {
        'host': os.getenv("EMAIL_HOST", "localhost"),
        'port': int(os.getenv("EMAIL_PORT", "587")),
        'username': os.getenv("EMAIL_HOST_USER", ""),
        'password': os.getenv("EMAIL_HOST_PASSWORD", ""),
        'use_tls': os.getenv("EMAIL_USE_TLS", "True") == "True",
    }

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

_raw_admin_url = os.getenv("DJANGO_ADMIN_URL", "admin/" if DEBUG else "").strip().lstrip("/")
DJANGO_ADMIN_URL = f"{_raw_admin_url.rstrip('/')}/" if _raw_admin_url else ""

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = int(os.getenv("SESSION_COOKIE_AGE", str(8 * 60 * 60)))
SESSION_EXPIRE_AT_BROWSER_CLOSE = os.getenv("SESSION_EXPIRE_AT_BROWSER_CLOSE", "True") == "True"

DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.getenv("DATA_UPLOAD_MAX_MEMORY_SIZE", str(5 * 1024 * 1024)))
FILE_UPLOAD_MAX_MEMORY_SIZE = int(os.getenv("FILE_UPLOAD_MAX_MEMORY_SIZE", str(5 * 1024 * 1024)))

if os.getenv("USE_X_FORWARDED_PROTO", "True" if not DEBUG else "False") == "True":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

_running_tests = len(sys.argv) > 1 and sys.argv[1] == "test"
RUNNING_TESTS = _running_tests
QR_HMAC_SECRET = os.getenv("QR_HMAC_SECRET", "").strip()
AUDIT_LOG_HMAC_SECRET = os.getenv("AUDIT_LOG_HMAC_SECRET", "").strip()
if not DEBUG:
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "True") == "True"
    CSRF_COOKIE_SECURE = os.getenv("CSRF_COOKIE_SECURE", "True") == "True"
    SECURE_SSL_REDIRECT = (
        False if _running_tests else os.getenv("SECURE_SSL_REDIRECT", "True") == "True"
    )
    SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = os.getenv("SECURE_HSTS_INCLUDE_SUBDOMAINS", "True") == "True"
    SECURE_HSTS_PRELOAD = os.getenv("SECURE_HSTS_PRELOAD", "True") == "True"
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"