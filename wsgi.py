"""Production WSGI entry point (use with gunicorn -w 1 --threads 16 wsgi:app)."""

from werkzeug.middleware.proxy_fix import ProxyFix

from blibili_by_ai_newer import app as flask_app, init_background_services

flask_app.wsgi_app = ProxyFix(flask_app.wsgi_app, x_for=1, x_proto=1, x_host=1)
init_background_services()

app = flask_app
