FROM node:22-bookworm-slim AS validator
RUN npm install --global @fission-ai/openspec@2.4.1 && openspec --version

FROM python:3.12-slim-trixie
WORKDIR /app
ENV PYTHONUNBUFFERED=1

RUN sed -i "s|http://deb.debian.org|https://deb.debian.org|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.txt
RUN python -m pip install --no-cache-dir uv==0.13.5

COPY --from=validator /usr/local/bin/node /usr/local/bin/node
COPY --from=validator /usr/local/lib/node_modules/@fission-ai/openspec /opt/openspec
RUN ln -s /opt/openspec/bin/openspec.js /usr/local/bin/openspec && openspec --version

COPY harn/ harn/
CMD ["python", "-m", "harn"]
