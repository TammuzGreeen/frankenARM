FROM python:3.12-alpine
RUN apk add --no-cache openssh-client
WORKDIR /app
COPY uarm_pull_client.py uarm_cleanup_client.py /app/
ENTRYPOINT ["python3", "-u"]
