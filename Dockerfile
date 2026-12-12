# Garmin map builder - everything in one image: Python UI server, Java (mkgmap + splitter),
# osmium-tool and pyhgtmap. Downloads and built maps live in the mounted volumes.
#
#   docker build -t garmin-map-builder .
#   docker run --rm -p 8765:8765 -v gmb-cache:/app/cache -v "$PWD/output:/app/output" garmin-map-builder
# the polygon check used before splitter/mkgmap (the runtime image only has a JRE)
FROM eclipse-temurin:17-jdk AS polycheck
COPY scripts/PolyCheck.java /src/
RUN javac --release 17 -d /out /src/PolyCheck.java

FROM python:3.12-slim-bookworm

ARG MKGMAP=mkgmap-r4924
ARG SPLITTER=splitter-r654

RUN apt-get update \
 && apt-get install -y --no-install-recommends openjdk-17-jre-headless osmium-tool curl unzip ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

WORKDIR /app

# mkgmap + splitter, pinned to the versions this project is tested with
RUN mkdir tools && cd tools \
 && for z in "$MKGMAP" "$SPLITTER"; do \
      curl -fsSL -o "$z.zip" "https://www.mkgmap.org.uk/download/$z.zip" && unzip -q "$z.zip" && rm "$z.zip"; \
    done \
 && ln -s "$MKGMAP" mkgmap && ln -s "$SPLITTER" splitter

# Python dependencies first, so code changes don't reinstall them
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock .python-version ./
# g++ only for packages without a prebuilt wheel on this CPU (pybind11-rdp on arm64), removed again after
RUN apt-get update && apt-get install -y --no-install-recommends g++ \
 && uv sync --frozen --no-dev --python /usr/local/bin/python3 \
 && apt-get purge -y --auto-remove g++ && rm -rf /var/lib/apt/lists/* /root/.cache
ENV PATH="/opt/venv/bin:$PATH"

COPY server.py builder.py preview.py region.py blocked.py ./
COPY data ./data
COPY scripts ./scripts
COPY --from=polycheck /out/PolyCheck.class ./scripts/
COPY style ./style
COPY web ./web

# shown under About; pass with: --build-arg APP_COMMIT=$(git rev-parse --short HEAD) --build-arg APP_DATE=$(git log -1 --format=%cs)
ARG APP_COMMIT=""
ARG APP_DATE=""
ENV APP_COMMIT=$APP_COMMIT APP_DATE=$APP_DATE

VOLUME ["/app/cache", "/app/output"]
EXPOSE 8765
CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8765"]
