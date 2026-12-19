# ansible-rulebook for ansible/rulebooks/cell-degraded.yml. Its rule engine runs on a JVM, hence the JRE.
FROM python:3.13-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends openjdk-21-jre-headless \
 && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir ansible-core==2.21.5 ansible-rulebook==1.3.2 ansible-runner aiohttp

ENV HOME=/home/eda JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd -m -u 10001 eda
USER eda
RUN ansible-galaxy collection install ansible.eda:==2.13.0

WORKDIR /work/ansible
CMD ["ansible-rulebook", "--rulebook", "rulebooks/cell-degraded.yml", "-i", "rulebooks/inventory.yml"]
