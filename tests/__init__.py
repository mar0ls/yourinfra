import logging.config

from django.conf import settings

# Sign-ins in tests would fill the output; assertLogs still captures them. Changing the setting (not just the
# logger) holds even when a test sets Django up again.
settings.LOGGING['handlers']['console'] = {'class': 'logging.NullHandler'}
logging.config.dictConfig(settings.LOGGING)

# Many requests from one address in a few seconds are normal in tests; the limit tests switch these on.
settings.RATE_LIMIT = settings.API_RATE_LIMIT = settings.ASSISTANT_RATE_LIMIT = settings.API_FAILURE_LIMIT = 0
