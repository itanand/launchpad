#!/bin/sh
set -e

echo "Running database migrations..."
alembic upgrade head

echo "Ensuring first admin user..."
python -m app.cli ensure-admin

echo "Starting API..."
if [ "$APP_ENV" = "development" ]; then
  exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
else
  exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers
fi
