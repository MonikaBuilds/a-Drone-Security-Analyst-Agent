FROM python:3.12-slim
WORKDIR /srv/aegis
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY static ./static
RUN mkdir -p /srv/aegis/data/uploads
ENV DATABASE_PATH=/srv/aegis/data/security.db UPLOAD_DIR=/srv/aegis/data/uploads
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
