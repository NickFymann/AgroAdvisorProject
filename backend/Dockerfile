FROM python:3.12.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/workspace/backend \
    HF_HOME=/models

WORKDIR /workspace/backend
COPY pyproject.toml ./
RUN python -c "import sys, tomllib, subprocess; p = tomllib.load(open('pyproject.toml', 'rb'))['project']; subprocess.check_call([sys.executable, '-m', 'pip', 'install', '--no-cache-dir', '--root-user-action=ignore', *p['dependencies'], *p['optional-dependencies']['test']])"
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 && rm -rf /var/lib/apt/lists/*
COPY app ./app
COPY migrations ./migrations
COPY scripts ./scripts
COPY tests ./tests
