FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN useradd --uid 10001 --create-home appuser

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# The build context is build/ai-agent; assemble the app package expected by app.* imports.
RUN mkdir -p /app/app
COPY __init__.py config.py main.py models.py ./app/
COPY agent/ ./app/agent/
COPY clients/ ./app/clients/

RUN chown -R 10001:10001 /app
USER 10001:10001

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
