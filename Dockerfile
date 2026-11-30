FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /srv
COPY pyproject.toml ./
RUN uv pip install --system -r pyproject.toml
COPY app ./app
RUN useradd --create-home appuser
USER appuser
EXPOSE 8000
