import os
import sys
import json
import subprocess
from google.cloud import pubsub_v1
from google.cloud import storage
from dotenv import load_dotenv

# --- CONFIGURATION ---
load_dotenv()

PROJECT_ID = os.getenv("PROJECT_ID")
SUBSCRIPTION_ID = os.getenv("SUBSCRIPTION_ID")
BASE_WATCH_FOLDER = os.getenv("BASE_WATCH_FOLDER")
WATCHER_SCRIPT_PATH = os.getenv("WATCHER_SCRIPT_PATH")
VENV_PYTHON_PATH = os.getenv("VENV_PYTHON_PATH")

# Fail-safe: Ensure all required environment variables are present
if not all([PROJECT_ID, SUBSCRIPTION_ID, BASE_WATCH_FOLDER, WATCHER_SCRIPT_PATH]):
    print("ERROR: Missing required configuration.")
    print("Please ensure PROJECT_ID, SUBSCRIPTION_ID, BASE_WATCH_FOLDER, and WATCHER_SCRIPT_PATH are in your .env file.")
    sys.exit(1)

# Ensure the base watch folder exists
os.makedirs(BASE_WATCH_FOLDER, exist_ok=True)


# --- CORE FUNCTIONS ---
def download_blob(bucket_name, source_blob_name, destination_file_name):
    """Downloads a blob from the bucket."""
    storage_client = storage.Client()
    bucket = storage_client.bucket(bucket_name)
    blob = bucket.blob(source_blob_name)
    blob.download_to_filename(destination_file_name)
    print(f"Downloaded {source_blob_name} to {destination_file_name}.")


def trigger_publisher_agent(user_id, local_file_path):
    """Dynamically routes the downloaded file to the Agent 2 processor."""
    
    # Filter out companion files. Only trigger the pipeline for actual videos.
    valid_extensions = {'.mp4', '.mov', '.mkv', '.webm', '.avi'}
    _, ext = os.path.splitext(local_file_path)
    
    if ext.lower() not in valid_extensions:
        print(f"[{user_id}] Downloaded companion file: {local_file_path}.")
        print(f"[{user_id}] Will wait to trigger the publisher until the video arrives.")
        return

    # Check if the watcher script exists at the path defined in .env
    if not os.path.exists(WATCHER_SCRIPT_PATH):
        print(f"ERROR: Cannot find publisher script at {WATCHER_SCRIPT_PATH}")
        return

    print(f"[{user_id}] Routing video {local_file_path} to Agent 2...")
    
    # Execute the script using the absolute path from the environment variable
    subprocess.Popen([VENV_PYTHON_PATH, WATCHER_SCRIPT_PATH, user_id, local_file_path])


def callback(message: pubsub_v1.subscriber.message.Message) -> None:
    """Triggered when a Pub/Sub message is received."""
    event_data = json.loads(message.data.decode("utf-8"))
    bucket_name = event_data.get("bucket")
    file_path = event_data.get("name")
    
    # Ignore GCS folder creation events (which end in '/')
    if file_path.endswith('/'):
        message.ack()
        return

    # Enforce Folder Prefix Strategy: Extract User ID from the GCS path
    path_parts = file_path.split('/')
    if len(path_parts) < 2:
        print(f"File '{file_path}' is not inside a user directory. Skipping.")
        message.ack()
        return
        
    user_id = path_parts[0]
    filename = path_parts[-1]
    
    # Create an isolated local directory for this specific user
    local_user_dir = os.path.join(BASE_WATCH_FOLDER, user_id)
    os.makedirs(local_user_dir, exist_ok=True)
    
    local_file_path = os.path.join(local_user_dir, filename)
    
    print(f"[{user_id}] New file detected. Downloading...")
    download_blob(bucket_name, file_path, local_file_path)
    
    # Acknowledge the message so Pub/Sub removes it from the queue
    message.ack() 
    
    # Trigger Agent 2
    trigger_publisher_agent(user_id, local_file_path)


def main():
    """Starts the persistent Pub/Sub listener."""
    subscriber = pubsub_v1.SubscriberClient()
    subscription_path = subscriber.subscription_path(PROJECT_ID, SUBSCRIPTION_ID)
    
    print(f"Agent 1 Active: Listening for multi-user uploads on {subscription_path}")
    print(f"Routing downloads to workspace: {BASE_WATCH_FOLDER}")
    print(f"Publisher Script Target: {WATCHER_SCRIPT_PATH}")
    
    streaming_pull_future = subscriber.subscribe(subscription_path, callback=callback)
    
    try:
        # Keep the main thread alive to listen for messages
        streaming_pull_future.result()
    except KeyboardInterrupt:
        print("\nAgent 1 shutting down...")
        streaming_pull_future.cancel()

if __name__ == "__main__":
    main()