from google_auth_oauthlib.flow import InstalledAppFlow

# Request permission to upload videos to YouTube
SCOPES = ['https://www.googleapis.com/auth/youtube.upload']

print("Starting Google Auth Window...")
flow = InstalledAppFlow.from_client_secrets_file('client_secrets.json', SCOPES)
creds = flow.run_local_server(port=0)

# 💾 THE MISSING PIECE: This writes the file to your disk!
with open('token.json', 'w') as token_file:
    token_file.write(creds.to_json())

print("\n[SUCCESS] Authentication complete!")
print("Your token.json file has officially been generated in this folder!")