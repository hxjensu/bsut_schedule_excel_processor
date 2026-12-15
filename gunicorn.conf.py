"""Bounded production WSGI server configuration for the Excel worker API."""

bind = "0.0.0.0:5000"
worker_class = "gthread"
workers = 1
threads = 4
timeout = 60
graceful_timeout = 20
keepalive = 2
accesslog = "-"
errorlog = "-"
capture_output = True


def post_worker_init(worker):
    # Keep exactly one Redis consumer in the sole Gunicorn worker process.
    from run import start_background_tasks

    start_background_tasks()
