FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV DATA_DIR=/data
ENV PORT=8080

WORKDIR /app
COPY server.py /app/server.py
COPY index.html /app/index.html

EXPOSE 8080

CMD ["python", "/app/server.py"]
