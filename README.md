# Sweeter

**A Simple Social Media Web Application Built with Flask and MongoDB**

Sweeter is a social media web application that allows users to share posts, interact with other users, and participate in conversations through comments and nested replies.

The application is built with Python Flask, MongoDB, and a lightweight frontend using HTML, CSS, JavaScript, jQuery, and Bulma CSS.

## Features

### Authentication
- User registration and login.
- JWT-based authentication.
- Authentication using HTTP cookies.
- Protected endpoints for authenticated users.

### User Profile
- User profile information.
- Profile picture support.
- User-specific content.

### Posts
- Create and display posts.
- Dynamic post rendering.
- Display posts in the main feed.

### Reactions
- Like posts.
- Star posts.
- Thumb reactions.

### Comment & Reply System
- Create comments on posts.
- Reply to existing comments.
- Nested replies with unlimited database hierarchy depth.
- Collapsible comment sections for each post.
- Real-time comment counter updates.
- Soft deletion to preserve conversation history.
- Comment ownership authorization.
- XSS protection for dynamically rendered content.

### Database
- MongoDB as the primary database.
- PyMongo for database operations.
- Database indexes for frequently queried comment data.
- Batch aggregation for comment counting in the post feed.

### Scheduled Posts & Publication Worker
Sweeter supports scheduling posts (including rich media, drafts, communities, privacy settings, and polls) and viewing schedules in `/scheduled-posts` and `/content-calendar`.

Because web deployments may run multiple Gunicorn/Flask workers, scheduled post publication is executed by a dedicated standalone CLI worker (`scheduled_worker.py`) outside the Flask process using atomic MongoDB `find_one_and_update` claims and stale-lease crash recovery.

- **Single pass (recommended for cron every minute):**
  ```bash
  python scheduled_worker.py --once
  ```
- **Continuous dedicated worker process (development / systemd / supervisor / Procfile):**
  ```bash
  python scheduled_worker.py --loop --interval 15
  ```
- Optional environment variables:
  - `SCHEDULED_WORKER_STALE_SECONDS` (default: `300`) — seconds before an unfinished `publishing` claim is recovered.
  - `SCHEDULED_WORKER_MAX_ATTEMPTS` (default: `3`) — maximum retry attempts for crashed claims.

## Tech Stack

| Category | Technology |
|---|---|
| Backend | Python, Flask |
| Database | MongoDB |
| Database Driver | PyMongo |
| Authentication | JWT (HS256) |
| Frontend | HTML, CSS, JavaScript |
| CSS Framework | Bulma CSS |
| JavaScript Library | jQuery |
| Configuration | Environment Variables |


**Sweeter** — A simple place to share thoughts and connect through conversations.
