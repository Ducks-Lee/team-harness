# 데이터 묶음과 하네스 검사(코드 모양·계층, 규칙 파일, ML 동작 보존): Spark용 Java 17은 bookworm에 있다.
# 스크립트 시험이 git을 부르므로 git도 넣는다.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends openjdk-17-jre-headless procps libgomp1 git && rm -rf /var/lib/apt/lists/*
COPY data-pipeline/requirements.txt data-pipeline/requirements-dev.txt /req/data-pipeline/
RUN pip install --no-cache-dir -r /req/data-pipeline/requirements-dev.txt pyspark==4.2.0 "fakeredis[lua]" boto3==1.44.13 mlflow-skinny==3.18.0 "psycopg[binary]==3.3.9" "ruff==0.17.7" pytest pyyaml
