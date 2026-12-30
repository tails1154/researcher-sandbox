FROM debian:bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential python3 python3-pip git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --home-dir /home/agent --uid 1000 --shell /bin/bash agent \
 && mkdir -p /home/agent/.trash \
 && chown -R agent:agent /home/agent

RUN rm -f /etc/apt/sources.list.d/debian.sources
RUN printf 'APT::Sandbox::User "root";\nDir::Cache::archives "/tmp/apt-archives";\nDir::State::lists "/tmp/apt-lists";\n' > /etc/apt/apt.conf.d/99sandbox-root

COPY sources.list /etc/apt/sources.list
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0555 /entrypoint.sh
USER agent
WORKDIR /home/agent
ENTRYPOINT ["/entrypoint.sh"]
