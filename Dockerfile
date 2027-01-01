# The public demo, and only that: the app, the invented sample and the example settings.
# Files are named one by one here and in .dockerignore, so one nobody listed stays out.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

# Security fixes newer than the base image. pip goes: nothing is installed, so it is only
# something to attack.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* \
    && pip uninstall -y pip \
    && useradd --no-create-home --shell /usr/sbin/nologin trans

WORKDIR /srv
COPY LICENSE NOTICE config.example.json pricing.json portfolio.py xirr.py ./
COPY app/ app/
COPY samples/demo.db samples/

# The code belongs to root and the app does not run as root. It writes one folder: the copy
# of the sample it makes each day.
RUN python -m compileall -q app && install -d -o trans .demo
USER trans

ARG VERSION=dev
ENV TRANS_PUBLIC_DEMO=1 TRANS_VERSION=$VERSION PORT=8080 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
STOPSIGNAL SIGINT
CMD ["python", "app/server.py"]
