FROM python:3.14-alpine

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY check_ros_update.py .

RUN mkdir -p /app/data

ENV DATA_DIR=/app/data

CMD ["python", "-u", "check_ros_update.py"]
