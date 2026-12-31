FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=10001:10001 server.py /app/server.py
RUN chmod 0444 /app/server.py
EXPOSE 8000
CMD ["python", "server.py"]
