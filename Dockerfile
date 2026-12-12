FROM python:3.12-slim

WORKDIR /app

# Standard library only. No pip packages.
COPY . .

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8766

# Render sets PORT. The process binds 0.0.0.0:$PORT when PORT is set.
CMD ["python3", "-B", "app.py"]
