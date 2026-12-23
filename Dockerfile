# Everything is fixed to one exact version. The README, "Update the libraries", says how to move them.
# Finished downloads are kept between tries, so a slow connection does not start again from nothing.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS base
WORKDIR /app
ENV PYTHONPATH=/app/src:/app PYTHONDONTWRITEBYTECODE=1 PIP_ROOT_USER_ACTION=ignore PIP_DISABLE_PIP_VERSION_CHECK=1

FROM base AS test
COPY requirements-dev.lock ./
RUN --mount=type=cache,target=/root/.cache/pip for try in 1 2 3 4 5; do \
      pip install -q --retries 10 --timeout 120 --require-hashes -r requirements-dev.lock && exit 0; echo "Download broke off. Trying again..."; sleep 3; done; exit 1
COPY pyproject.toml ./
COPY src ./src
COPY agent ./agent
COPY sim ./sim
COPY evals ./evals
COPY checks ./checks
COPY tests ./tests
COPY docs ./docs
CMD ["sh", "-c", "ruff check . && ruff format --check . && mypy && pytest --cov=agent_pass --cov=agent --cov-branch"]

FROM base AS app
COPY requirements.lock ./
RUN --mount=type=cache,target=/root/.cache/pip for try in 1 2 3 4 5; do \
      pip install -q --retries 10 --timeout 120 --require-hashes -r requirements.lock && exit 0; echo "Download broke off. Trying again..."; sleep 3; done; exit 1
RUN useradd -m app && mkdir /log-head /outside && chown app /log-head /outside
COPY src ./src
COPY agent ./agent
COPY sim ./sim
COPY evals ./evals
USER app
EXPOSE 8000
CMD ["python", "-c", "print('Start this with docker compose.')"]
