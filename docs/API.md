# Wizarr API Documentation

Wizarr provides a comprehensive REST API with **automatic OpenAPI/Swagger documentation**.

## Interactive Documentation

- **📖 Swagger UI**: `http://your-wizarr-instance/api/docs/`
- **📋 OpenAPI Spec**: `http://your-wizarr-instance/api/swagger.json`

The interactive documentation provides:
- Real-time API testing interface  
- Complete request/response schemas
- Authentication examples
- Error code explanations

## Quick Start

### Authentication

All API endpoints require authentication using an API key:

```bash
curl -H "X-API-Key: your_api_key_here" \
     http://your-wizarr-instance/api/status
```

### API Key Management

1. Log into your Wizarr web interface
2. Navigate to **Settings → API Keys**
3. Click **"Create API Key"**
4. Copy the generated key (shown only once)

### Available Endpoints

The API is organized into the following sections:

- **Status**: System statistics
- **Version**: The installed Wizarr version
- **Users**: User management across media servers
- **Invitations**: Invitation creation and management
- **Libraries**: Media library information
- **Servers**: Configured media server details
- **API Keys**: API key management
- **Activity**: Playback statistics from the Activity tab

### Example Usage

```python
import requests

API_KEY = "your_api_key_here"
BASE_URL = "http://your-wizarr-instance/api"
headers = {"X-API-Key": API_KEY}

# Get system status
response = requests.get(f"{BASE_URL}/status", headers=headers)
print(response.json())

# Create invitation
data = {"server_ids": [1], "expires_in_days": 7, "duration": "30", "unlimited": False}

response = requests.post(
    f"{BASE_URL}/invitations",
    headers={**headers, "Content-Type": "application/json"},
    json=data,
)

if response.status_code == 201:
    invitation = response.json()
    # "url" is a path, for example /j/ABC123DEF4
    print(f"Invitation URL: https://join.example.com{invitation['invitation']['url']}")
```

### Make a Full Link

The `url` of an invitation (`/j/<code>`) and of a password reset (`/reset/<code>`) is a path, without a host. To make a full link, put the address that your guests use before it, for example `https://join.example.com` + `/j/ABC123DEF4`. The **Public Address** setting does not change this value.

### Invitations for a Number of People

Add `max_people` to `POST /api/invitations` to make an invitation that a set number of people can use:

```bash
curl -X POST -H "X-API-Key: your_api_key_here" -H "Content-Type: application/json" \
     -d '{"server_ids": [1], "expires_in_days": 7, "max_people": 5}' \
     "http://your-wizarr-instance/api/invitations"
```

| Field | Description |
| --- | --- |
| `max_people` | Optional. The number of people, from 2 to 1000. Without it, or with `null`, `unlimited` works as before: `true` is the default, and `false` is for one person. |
| `unlimited` | With `max_people`, the default is `false`. The two together (`"unlimited": true`) give the status `400`. |

The answers of `GET /api/invitations` and `POST /api/invitations` have two fields for this:

| Field | Description |
| --- | --- |
| `max_people` | The number of people, or `null` for an invitation for one person or an unlimited invitation. |
| `places_used` | The number of people who joined, or `null` when `max_people` is `null`. |

The `status` becomes `used` only when all places are used. One person takes one place, on one server or on many. When you delete a guest, the place stays used. See [Invitations](using-wizarr/invitations.md).

### Label, Name and Message

`POST /api/invitations` takes three optional texts, and the answers of `GET /api/invitations` and `POST /api/invitations` have them:

| Field | Description |
| --- | --- |
| `label` | A note for the admins, 100 characters or fewer. Guests never see it. |
| `guest_name` | The name of the guest for the [wizard steps](using-wizarr/customise-steps.md#variables-of-the-invitation), 100 characters or fewer. |
| `guest_message` | The message for the guest for the wizard steps, 1000 characters or fewer. |

Everybody who has the link can read `guest_name` and `guest_message`. Without a text, the value is `null`. A text that is too long gives the status `400`.

The **Invitation defaults** in the settings have no effect on the API.

### Delete or Disable a User

- `DELETE /api/users/{id}` deletes the account on the media server, and then the user in Wizarr.
- `POST /api/users/{id}/disable` disables the account on the media server. Plex, Navidrome, Drop and Calibre-Web NextGen cannot disable an account: there, Wizarr deletes the user.

When the media server refuses the request or does not answer, the status is `502`, the JSON body has an `error`, and the user stays in Wizarr. Try again later. A disable that fails never deletes the user. An account that the server no longer has counts as deleted, but not on Calibre-Web NextGen: see [Calibre-Web NextGen](cwng/README.md).

### Enable a User

`POST /api/users/{id}/enable` enables the account on the media server, but keeps the expiry date. Wizarr disables an account with an expiry date in the past again (or deletes it, if **Expiry Action** is now **Delete User**), so change the date first with `PUT /api/users/{id}/update-expiry`.

### Activity Statistics

Three endpoints give the playback statistics of the **Activity** tab:

- `GET /api/activity/stats`: the totals of the dashboard (sessions, users, watch time and average session length)
- `GET /api/activity/users`: the sessions and the watch time of each user
- `GET /api/activity/content`: the plays and the watch time of each movie or series

All three accept these query parameters:

| Parameter | Description |
| --- | --- |
| `days` | Days back from now. The default is `30`. Use `0` for all time. |
| `start`, `end` | A period, as ISO 8601 dates or date-times (for example `2026-09-01`). Values without a time zone are UTC. A date in `end` includes the whole day. Do not use them together with `days`. |
| `server_id` | Count only the sessions on this media server. |
| `username` | Count only the sessions of this user. |
| `limit` | `users` and `content` only. The maximum number of rows, from 1 to 1000. The default is `100`. |

Durations are in seconds. Watch time counts only the sessions that have stopped. Like the dashboard, the statistics do not include sessions with an Unknown user, title or device.

```bash
curl -H "X-API-Key: your_api_key_here" \
     "http://your-wizarr-instance/api/activity/stats?start=2026-09-01&end=2026-09-30"
```

```json
{
  "start": "2026-09-01T00:00:00+00:00",
  "end": "2026-10-01T00:00:00+00:00",
  "total_sessions": 843,
  "unique_users": 11,
  "total_watch_time_seconds": 1850401,
  "avg_session_length_seconds": 2044
}
```

### Version

`GET /api/version` gives the installed Wizarr version. Update monitors, for example Argus, can read it. A local build without a release version gives `"dev"`.

```bash
curl -H "X-API-Key: your_api_key_here" \
     "http://your-wizarr-instance/api/version"
```

```json
{
  "version": "v2026.10.0"
}
```

## Interactive Testing

Visit `/api/docs/` on your Wizarr instance to:
- Browse all available endpoints
- Test API calls directly in your browser
- View detailed request/response examples
- Download the OpenAPI specification

The Swagger UI provides the most up-to-date and complete API documentation.