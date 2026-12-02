# The eumdac-store CLI, built from a wheel in dist/ (uv build --wheel).
FROM python:3.12-slim

COPY dist/*.whl /tmp/
RUN pip install --no-cache-dir --disable-pip-version-check /tmp/*.whl && rm /tmp/*.whl \
    && useradd --create-home --uid 1000 eumdac

USER eumdac
# eumdac-store reads ./.env; start in an empty directory
WORKDIR /home/eumdac/work
ENTRYPOINT ["eumdac-store"]
