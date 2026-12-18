FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir Pillow==12.2.0
RUN pip install --only-binary=:all: --no-cache-dir cryptography==46.0.7
COPY *.py /app/server/
COPY web/ /app/server/web/
ENV PYTHONDONTWRITEBYTECODE=1
CMD ["python", "-m", "server"]
