import datetime
import os
from flask import Flask, request, jsonify
from flask_cors import CORS
from google.cloud import storage
# Import load_dotenv to read the .env file
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

app = Flask(__name__)
CORS(app)

# Initialize GCS Client
storage_client = storage.Client()

# Read the bucket name from the environment variables
GCS_BUCKET_NAME = os.getenv("BUCKET_NAME")

# Safety Check: Warn immediately if the server boots up without the config
if not GCS_BUCKET_NAME:
    raise ValueError("CRITICAL: GCS BUCKET_NAME is not set in the environment or .env file.")

@app.route('/api/get-upload-link', methods=['POST'])
def get_upload_link():
    data = request.json
    user_id = data.get('userId')
    filename = data.get('filename')
    content_type = data.get('contentType')

    if not user_id or not filename:
        return jsonify({"error": "Missing userId or filename"}), 400

    try:
        # Target path format: {userId}/{filename}
        blob_name = f"{user_id}/{filename}"
        
        # Reference the dynamically parsed bucket name
        bucket = storage_client.bucket(GCS_BUCKET_NAME)
        blob = bucket.blob(blob_name)

        # Generate a secure PUT Signed URL valid for 15 minutes
        url = blob.generate_signed_url(
            version="v4",
            expiration=datetime.timedelta(minutes=15),
            method="PUT",
            content_type=content_type
        )

        return jsonify({
            "uploadUrl": url,
            "bucket": GCS_BUCKET_NAME,
            "path": blob_name
        })

    except Exception as e:
        return jsonify({"error": f"Failed to generate signed URL: {str(e)}"}), 500

if __name__ == '__main__':
    # Make sure port 5000 is open in your GCP Firewall rules for VM connectivity
    app.run(host='0.0.0.0', port=5000)