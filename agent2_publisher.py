#!/usr/bin/env python3
"""
watcher.py — Multi-User Automated Video Publishing Agent (Event-Driven)
Triggered dynamically by Agent 1 (Pub/Sub Dispatcher) when a new file finishes downloading.
Loads user credentials to publish to individual YouTube, Facebook, and Instagram accounts.
"""

import json
import logging
import os
import sys
import time
from pathlib import Path
import requests

from dotenv import dotenv_values
from google.genai import client as gemini_client
from google.genai import types
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google.cloud import storage

# ---------------------------------------------------------------------------
# Master Platform Configuration
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).parent.resolve()
BASE_WATCH_FOLDER = BASE_DIR / "watch_folder"
BASE_CONFIG_FOLDER = BASE_DIR / "users_config"
STATE_FILE = BASE_DIR / ".autopublish_state.json"

RETENTION_DAYS = 7

BASE_WATCH_FOLDER.mkdir(parents=True, exist_ok=True)
BASE_CONFIG_FOLDER.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  [%(process)d] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(BASE_DIR / "autopublish.log", encoding="utf-8"),
    ],
)
log = logging.getLogger("autopublish")

YT_SCOPES = ['https://www.googleapis.com/auth/youtube.upload']

# ---------------------------------------------------------------------------
# Helper State Tracking Utilities
# ---------------------------------------------------------------------------
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log.warning("State file was corrupted, starting fresh.")
    return {"processed": []}

def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")

def cleanup_old_posted_files() -> None:
    """Cleans up posted videos older than RETENTION_DAYS across all user folders."""
    if RETENTION_DAYS <= 0:
        return
    cutoff = time.time() - (RETENTION_DAYS * 86400)
    removed = 0
    
    for user_dir in BASE_WATCH_FOLDER.iterdir():
        if user_dir.is_dir():
            posted_dir = user_dir / "posted"
            if posted_dir.exists():
                for f in posted_dir.iterdir():
                    if f.is_file() and f.stat().st_mtime < cutoff:
                        f.unlink()
                        removed += 1
    if removed:
        log.info(f"Cleaned up {removed} old file(s) from user posted/ directories.")

# ---------------------------------------------------------------------------
# Step 1 — Content Copy Generation via Gemini 2.5 Flash
# ---------------------------------------------------------------------------
def generate_descriptions(video_path: Path, user_config: dict, user_id: str) -> dict:
    from pydantic import BaseModel
    
    log.info(f"[{user_id}] -> Extracting context for metadata generation...")
    gemini_key = user_config.get("GEMINI_API_KEY")
    if not gemini_key:
         raise ValueError("GEMINI_API_KEY missing in user .env")
         
    ai = gemini_client.Client(api_key=gemini_key)
    
    notes_path = video_path.with_suffix(".txt")
    notes = ""

    if notes_path.exists():
        try:
            notes = notes_path.read_text(encoding="utf-8").strip()
        except Exception as e:
            log.warning(f"[{user_id}] Could not read companion text file: {e}.")

    podcast_name = user_config.get("PODCAST_NAME", "the show")
    brand_voice = user_config.get("BRAND_VOICE", "warm and engaging")

    prompt = (
        f"You are an expert social media manager writing social captions for \"{podcast_name}\". "
        f"Brand voice: {brand_voice}.\n\n"
        f"Analyze the core topic from the video file name: '{video_path.name}'.\n"
    )
    
    if notes:
        prompt += f"\nCRITICAL CONTEXT:\n{notes}\n use these notes to generate the descriptions.\n"
        
    prompt += (
        "\nIMPORTANT FORMATTING RULES:\n"
        "1. Do NOT write a single massive paragraph.\n"
        "2. You MUST use double newlines (\\n\\n) to create distinct paragraphs.\n"
        "3. Use bullet points or emojis for key takeaways to make it scannable.\n"
        "4. Place all hashtags cleanly on their own separate line at the very bottom.\n"
        "5. Return a valid JSON object matching the requested schema."
    )

    class SocialCaptions(BaseModel):
        youtube_title: str
        youtube_description: str
        instagram_caption: str
        facebook_caption: str

    response = ai.models.generate_content(
        model='gemini-2.5-flash',
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=SocialCaptions,
        ),
    )

    raw_metadata = json.loads(response.text)
# NEW: Force-convert literal '\\n' strings into actual Python newlines
    for key in raw_metadata:
        if isinstance(raw_metadata[key], str):
            raw_metadata[key] = raw_metadata[key].replace('\\n', '\n')
            
    return raw_metadata

# ---------------------------------------------------------------------------
# Step 2 — Multi-Channel YouTube Upload Integration
# ---------------------------------------------------------------------------
def get_youtube_service(user_id: str):
    creds = None
    token_path = BASE_CONFIG_FOLDER / user_id / 'token_channel.json'
    
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), YT_SCOPES)
        
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(token_path, 'w') as token:
                token.write(creds.to_json())
        else:
            raise RuntimeError(f"YouTube Token missing or invalid for user {user_id}. Re-run auth.py.")
            
    return build('youtube', 'v3', credentials=creds)

def upload_to_youtube(video_path: Path, metadata: dict, user_config: dict, user_id: str):
    auto_publish = user_config.get("AUTO_PUBLISH", "false").strip().lower() == "true"
    status = "public" if auto_publish else "unlisted"
    
    body = {
        'snippet': {
            'title': metadata['youtube_title'][:100],
            'description': metadata['youtube_description'],
            'categoryId': '22'
        },
        'status': {
            'privacyStatus': status
        }
    }

    log.info(f"[{user_id}] -> Initializing YouTube upload...")
    try:
        youtube = get_youtube_service(user_id)
        media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype='video/*')
        request = youtube.videos().insert(part=','.join(body.keys()), body=body, media_body=media)
        
        response = request.execute()
        log.info(f"[{user_id}] -> [SUCCESS] Uploaded to YouTube. Video ID: {response.get('id')}")
    except Exception as e:
        log.error(f"[{user_id}] -> [ERROR] Failed YouTube Upload: {e}")
        raise e

# ---------------------------------------------------------------------------
# Step 3 — Direct Meta Graph API Uploads
# ---------------------------------------------------------------------------
def upload_to_facebook(video_path: Path, metadata: dict, user_config: dict, user_id: str):
    fb_page_id = user_config.get("FACEBOOK_PAGE_ID", "").strip()
    meta_token = user_config.get("META_ACCESS_TOKEN", "").strip()
    auto_publish = user_config.get("AUTO_PUBLISH", "false").strip().lower() == "true"
    
    if not fb_page_id or not meta_token:
        log.warning(f"[{user_id}] -> Facebook Page ID / Meta Token missing. Skipping Facebook.")
        return

    file_size = video_path.stat().st_size
    url = f"https://graph.facebook.com/v20.0/{fb_page_id}/videos"
    
    try:
        log.info(f"[{user_id}] -> Initiating Facebook Resumable Chunked Session...")
        start_payload = {'upload_phase': 'start', 'access_token': meta_token, 'file_size': file_size}
        res = requests.post(url, data=start_payload).json()
        if 'upload_session_id' not in res:
            log.error(f"[{user_id}] Facebook init failed: {res}")
            return
            
        session_id = res['upload_session_id']
        start_offset, end_offset = int(res['start_offset']), int(res['end_offset'])
        
# Phase 2: Transfer
        with open(video_path, 'rb') as f:
            while start_offset < file_size:
                f.seek(start_offset)
                chunk_size = end_offset - start_offset
                chunk_data = f.read(chunk_size)
                
                transfer_payload = {
                    'upload_phase': 'transfer', 
                    'access_token': meta_token, 
                    'upload_session_id': session_id, 
                    'start_offset': start_offset
                }
                
                # Add timeout=60 to prevent network freezing
                chunk_res = requests.post(url, data=transfer_payload, files={'video_file_chunk': chunk_data}, timeout=120).json()
                
                # Properly calculate the next chunk based on Facebook's response
                if 'start_offset' in chunk_res and 'end_offset' in chunk_res:
                    start_offset = int(chunk_res['start_offset'])
                    end_offset = int(chunk_res['end_offset'])
                else:
                    # Mathematical fallback
                    start_offset = end_offset
                    end_offset = min(start_offset + chunk_size, file_size)                
        finish_payload = {
            'upload_phase': 'finish', 'access_token': meta_token, 'upload_session_id': session_id,
            'description': metadata['facebook_caption'], 'published': 'true' if auto_publish else 'false',
            'no_story': 'false', 'secret': 'false'
        }
        finish_res = requests.post(url, data=finish_payload).json()
        
        video_id = finish_res.get('video_id') or finish_res.get('id')
        if video_id:
            log.info(f"[{user_id}] -> [SUCCESS] Uploaded to Facebook: https://www.facebook.com/watch/?v={video_id}")
        else:
            log.info(f"[{user_id}] -> [SUCCESS] Facebook upload submitted.")
            
    except Exception as e:
        log.error(f"[{user_id}] Failed Facebook chunked execution: {e}")
        raise e

def upload_to_instagram(video_path: Path, metadata: dict, user_config: dict, user_id: str):
    ig_account_id = user_config.get("INSTAGRAM_ACCOUNT_ID", "").strip()
    bucket_name = user_config.get("GCS_BUCKET_NAME", "").strip()
    meta_token = user_config.get("META_ACCESS_TOKEN", "").strip()
    
    if not ig_account_id or not bucket_name or not meta_token:
        log.warning(f"[{user_id}] -> Instagram setup incomplete. Skipping Instagram.")
        return

    log.info(f"[{user_id}] -> Starting Instagram multi-phase pipeline...")
    safe_filename = f"ig_stage_{int(time.time())}.mp4"
    public_url = f"https://storage.googleapis.com/{bucket_name}/{safe_filename}"
    blob = None  
    
    try:
        log.info(f"[{user_id}]    [1/5] Mirroring video to GCS Bucket: {safe_filename}...")
        storage_client = storage.Client()
        bucket = storage_client.bucket(bucket_name)
        blob = bucket.blob(safe_filename)  
        blob.upload_from_filename(str(video_path))

        log.info(f"[{user_id}]    [3/5] Registering target video link with Instagram...")
        graph_url = f"https://graph.facebook.com/v20.0/{ig_account_id}/media"
        container_payload = {'media_type': 'REELS', 'video_url': public_url, 'caption': metadata['instagram_caption'], 'access_token': meta_token}
        container_res = requests.post(graph_url, data=container_payload).json()
        
        if 'id' not in container_res:
            log.error(f"[{user_id}] Instagram init failed: {container_res}")
            return
            
        creation_id = container_res['id']

        log.info(f"[{user_id}]    [4/5] Waiting for Meta to finish encoding (Polling)...")
        status_url = f"https://graph.facebook.com/v20.0/{creation_id}"
        for attempt in range(30):
            time.sleep(10)
            status_res = requests.get(status_url, params={'fields': 'status_code,status', 'access_token': meta_token}).json()
            status_code = status_res.get('status_code', 'EXPIRED')
            if status_code == 'FINISHED':
                break
            elif status_code == 'ERROR':
                log.error(f"[{user_id}] Instagram server failed parsing layout: {status_res}")
                return
        else:
            log.error(f"[{user_id}] Instagram processing timed out.")
            return

        log.info(f"[{user_id}]    [5/5] Deploying video live to Instagram Reels!")
        publish_url = f"https://graph.facebook.com/v20.0/{ig_account_id}/media_publish"
        publish_res = requests.post(publish_url, data={'creation_id': creation_id, 'access_token': meta_token}).json()
        
        if 'id' in publish_res:
            log.info(f"[{user_id}] -> [SUCCESS] Uploaded to Instagram. Post ID: {publish_res.get('id')}")

    except Exception as e:
        log.error(f"[{user_id}] Failed Instagram synchronization: {e}")
        raise e
    finally:
        if blob is not None and blob.exists():
            blob.delete()
            log.info(f"[{user_id}]    -> [CLEANUP] Staging file scrubbed from GCS Bucket.")

# ---------------------------------------------------------------------------
# Automation Orchestrator Pipeline
# ---------------------------------------------------------------------------
def process_video(video_path: Path, state: dict, user_id: str) -> None:
    log.info(f"[{user_id}] Processing pipeline initiated for: {video_path.name}")
    
    user_env_path = BASE_CONFIG_FOLDER / user_id / ".env"
    if not user_env_path.exists():
        log.error(f"[{user_id}] Configuration not found at {user_env_path}. Aborting.")
        return
        
    user_config = dotenv_values(user_env_path)

    try:
        descriptions = generate_descriptions(video_path, user_config, user_id)
        log.info(f"[{user_id}] -> Text summaries generated via Gemini")

        upload_to_youtube(video_path, descriptions, user_config, user_id)
        upload_to_facebook(video_path, descriptions, user_config, user_id)
        upload_to_instagram(video_path, descriptions, user_config, user_id)

        # Move to User's specific "posted" directory upon success
        user_posted_dir = video_path.parent / "posted"
        user_posted_dir.mkdir(exist_ok=True)
        video_path.rename(user_posted_dir / video_path.name)

        notes_path = video_path.with_suffix(".txt")
        if notes_path.exists():
            notes_path.unlink()

        # Save absolute path to state file as an audit log
        state["processed"].append(str(video_path.resolve()))
        save_state(state)
        log.info(f"[{user_id}] Pipeline completed successfully for {video_path.name}.")

    except Exception as exc:
        log.exception(f"[{user_id}] Failed processing flow for {video_path.name}: {exc}")
        user_failed_dir = video_path.parent / "failed"
        user_failed_dir.mkdir(exist_ok=True)
        try:
            video_path.rename(user_failed_dir / video_path.name)
        except FileNotFoundError:
            pass

def main():
    if len(sys.argv) < 3:
        print("Usage: python3 watcher.py <user_id> <video_path>")
        sys.exit(1)
        
    user_id = sys.argv[1]
    video_path_str = sys.argv[2]
    video_path = Path(video_path_str).resolve()
    
    if not video_path.exists():
        log.error(f"[{user_id}] Target video not found: {video_path}")
        sys.exit(1)

    state = load_state()
    
    # Prevent duplicate runs if Agent 1 accidentally triggers twice for the same file
    if str(video_path) in state.get("processed", []):
        log.info(f"[{user_id}] File already processed according to state file: {video_path.name}. Skipping.")
        sys.exit(0)
        
    # Execute the primary processing flow
    process_video(video_path, state, user_id)
    
    # Clean up old files across the system after a successful run
    cleanup_old_posted_files()

if __name__ == "__main__":
    main()