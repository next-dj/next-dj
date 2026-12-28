FROM ubuntu:24.04
RUN apt-get update -qq && apt-get install -y -qq valgrind ca-certificates python3-pip libc6-dbg git > /dev/null
RUN pip3 install -q --break-system-packages uv
WORKDIR /env
COPY pyproject.toml uv.lock README.md ./
ENV UV_PROJECT_ENVIRONMENT=/venv UV_LINK_MODE=copy
RUN uv sync --locked --dev --group codspeed --python 3.13 --no-install-project -q
COPY measure.sh costs.py /
WORKDIR /work
ENTRYPOINT ["bash", "/measure.sh"]
