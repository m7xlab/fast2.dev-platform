FROM python:3.11.15-slim-bookworm
LABEL maintainer=support@fast2.dev

WORKDIR /app

# Install required packages
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the application code
COPY customer_data_governance_hub_operator.py .

# Set environment variables
ENV PYTHONUNBUFFERED=1

# Run the script
ENTRYPOINT ["python", "customer_data_governance_hub_operator.py"] 