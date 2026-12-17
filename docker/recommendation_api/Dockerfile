# 추천 API 묶음: GitHub 우분투 러너와 같은 파이썬 3.12. slim 이미지에는 LightGBM이 쓰는 libgomp가 없어 따로 넣는다.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 git && rm -rf /var/lib/apt/lists/*
COPY web/recommendation_api/requirements.txt /req/web/recommendation_api/requirements.txt
RUN pip install --no-cache-dir -r /req/web/recommendation_api/requirements.txt pytest
