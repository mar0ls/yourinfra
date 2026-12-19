# Read by gunicorn from the working directory. The command line in the Dockerfile sets the workers.
import os

if os.getenv('YOURINFRA_LOG_FORMAT') == 'json':
    # The fields of one request as a JSON object; gunicorn escapes quotes in the values it fills in.
    access_log_format = ('{"time": "%(t)s", "logger": "gunicorn.access", "client": "%(h)s", "method": "%(m)s", '
                         '"path": "%(U)s", "status": %(s)s, "bytes": "%(B)s", "duration_ms": %(M)s, '
                         '"user_agent": "%(a)s"}')
    logconfig_dict = {
        'version': 1,
        'disable_existing_loggers': False,
        'formatters': {'json': {'()': 'infra.logs.JsonFormatter'}, 'raw': {'format': '%(message)s'}},
        'handlers': {'error': {'class': 'logging.StreamHandler', 'formatter': 'json', 'stream': 'ext://sys.stderr'},
                     'access': {'class': 'logging.StreamHandler', 'formatter': 'raw', 'stream': 'ext://sys.stdout'}},
        'root': {'handlers': ['error'], 'level': 'INFO'},
        'loggers': {'gunicorn.error': {'handlers': ['error'], 'level': 'INFO', 'propagate': False},
                    'gunicorn.access': {'handlers': ['access'], 'level': 'INFO', 'propagate': False}},
    }
