FROM python:3.12-slim
WORKDIR /srv/aegis
COPY requirements.txt .
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY static ./static
COPY models ./models
COPY data ./data
RUN mkdir -p /srv/aegis/data/uploads
ENV DATABASE_PATH=/srv/aegis/data/security.db UPLOAD_DIR=/srv/aegis/data/uploads YOLO_MODEL=models/yolo11n.pt PORT=8000
EXPOSE 8000 7860
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
