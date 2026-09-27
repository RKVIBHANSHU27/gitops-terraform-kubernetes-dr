FROM python:3.12-slim

WORKDIR /app
COPY app.py /app/app.py
RUN mkdir /data && chown 10001:10001 /data
USER 10001:10001
ENV DB_PATH=/data/records.sqlite3 PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "/app/app.py"]
