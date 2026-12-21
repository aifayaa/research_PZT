FROM python:3.11-slim-trixie
RUN apt-get update && apt-get upgrade -y && apt-get clean
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 AWS_DEFAULT_REGION=eu-west-3
WORKDIR /app
COPY requirements-experiment.lock requirements-cloud.lock ./
RUN pip install --no-cache-dir -r requirements-cloud.lock
COPY requirements-baseline.lock requirements-analysis.R ./
COPY pzt_core ./pzt_core
COPY pzt_transfer_v2 ./pzt_transfer_v2
COPY pzt_semantic ./pzt_semantic
COPY pzt_exploratory ./pzt_exploratory
COPY pzt_detailed ./pzt_detailed
COPY pzt_experiment ./pzt_experiment
COPY deploy/chart ./deploy/chart
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin chart
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "pzt_experiment.cloud", "--config", "/config/runtime.json"]
