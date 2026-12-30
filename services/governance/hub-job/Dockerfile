FROM python:3.11.18-slim-bookworm
LABEL maintainer=support@fast2.dev
RUN apt-get update \
 && apt-get upgrade -y \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install required packages
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the application code
COPY customer_data_governance_hub_operator.py .

# Set environment variables
ENV PYTHONUNBUFFERED=1

# Run the script
USER 10001
ENTRYPOINT ["python", "customer_data_governance_hub_operator.py"] 