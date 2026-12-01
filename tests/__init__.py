import logging.config

from django.conf import settings

# Sign-ins in tests would fill the output; assertLogs still captures them. Changing the setting (not just the
# logger) holds even when a test sets Django up again.
settings.LOGGING['handlers']['console'] = {'class': 'logging.NullHandler'}
logging.config.dictConfig(settings.LOGGING)
