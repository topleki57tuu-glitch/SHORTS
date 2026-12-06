import requests
import json

url = "http://localhost:20128/v1/messages"
headers = {
    "x-api-key": "sk-a0b8d2843ae73bc1-98a23b-fb374a09",
    "content-type": "application/json",
    "anthropic-version": "2023-06-01"
}
body = {
    "model": "kr/claude-sonnet-4.5",
    "max_tokens": 10,
    "messages": [
        {"role": "user", "content": "hello"}
    ]
}

try:
    response = requests.post(url, headers=headers, json=body)
    print(f"Status Code: {response.status_code}")
    print(f"Response Headers: {dict(response.headers)}")
    print(f"Response Body: {response.text}")
except Exception as e:
    print(f"Error: {e}")
