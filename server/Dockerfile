FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir Pillow==12.2.0
COPY *.py /app/server/
COPY web/ /app/server/web/
ENV PYTHONDONTWRITEBYTECODE=1
CMD ["python", "-m", "server"]
