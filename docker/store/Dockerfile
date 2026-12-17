# 상점 웹 묶음: Django 시험은 따로 띄운 PostgreSQL 16 컨테이너에 붙는다.
# 화면 JavaScript 시험은 Node 22를 쓴다(GitHub 검사와 같은 판, 결과를 JUnit 형식으로 받으려면 20 이상이 필요).
FROM node:22-bookworm-slim AS node
FROM python:3.12-slim-bookworm
COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY web/requirements.txt /req/web/requirements.txt
RUN pip install --no-cache-dir -r /req/web/requirements.txt pytest pytest-django==4.11.1
