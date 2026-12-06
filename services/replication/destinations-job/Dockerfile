# Use an official Python runtime as a parent image
FROM python:3.11.15-slim-bookworm
LABEL maintainer=support@fast2.dev
RUN apt-get update \
 && apt-get upgrade -y \
 && rm -rf /var/lib/apt/lists/*

# Set the working directory to /app
WORKDIR /app

# Copy the current directory contents into the container at /app
COPY . /app

# Install any needed packages specified in requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Run app.py when the container launches
CMD ["python", "data_replication_destination.py"]
