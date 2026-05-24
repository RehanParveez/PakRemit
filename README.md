# PakRemit — Digital Wallet & Remittance Platform

Hello Friend,

See in Pakistan, nearly $30 billion comes in every year from Pakistanis living abroad. And the thing is, this money is a very big part of how our economy keeps running. But the systems people use to send this money are often unreliable. Money gets stuck mid-transfer, systems go down without warning, and there is no clear record of what actually happened to a transaction.

So in order to learn new concepts I worked on the PakRemit to understand how the real financial platforms actually solve these problems at scale. This is a complete backend system project which has 7 microservices, and each handles a separate part of the payment full process.

---

## The Core Idea Behind This Project

Now the thing is normally projects which are built for practice just store a wallet balance as a single number and they overwrite it directly. So the problem with that is if anything fails in the middle of an update, you lose the track of what actually happened. Real banks do not work this way.

In PakRemit, every single financial action is saved as a permanent event. The wallet balance is always calculated from the full history of those events, never overwritten. This is called Event Sourcing and this is how actual financial systems maintain their audit trails.

Beyond that, the system is split into 7 completely separate services, each with its own database and its own background worker. This way a failure in one service does not stop the rest of the platform.

---

## The 7 Services

**Identity Service — Port 8000**
Handles everything related to who the user is. Registration, login, JWT authentication, device tracking, account lockout after failed attempts, and the full KYC verification pipeline including biometric verification and tier-based limits.

**Wallet Service — Port 8001**
Handles where the money lives. Wallet creation, balance management, balance reservations during transactions, and fraud detection. The wallet database is horizontally sharded by user ID so even users go to shard 1 and odd users go to shard 2.

**Transaction Service — Port 8002**
Handles how money moves. P2P transfers, merchant payments, and refunds. Every transaction goes through a proper state machine steps like — initiated, validating, processing, clearing, settled, completed.
The transaction database is sharded by month so old data stays separate from current data.

**Record Service — Port 8003**
This is the immutable event log. Every financial action from the wallet and transaction services gets recorded here as a permanent event that can never be updated or deleted. The balance can always be rebuilt by replaying these events from the start.

**Forex Service — Port 8004**
Handles currency conversion. Stores exchange rates, caches them in Redis for one hour, and runs a background task every 15 minutes to keep the rates updated. Supports PKR, USD, GBP, and AED.

**Settlement Service — Port 8005**
Handles settlements. Parses uploaded bank statements, matches them against internal transaction records, calculates confidence scores for each match, and flags differences for the finance team to resolve.

**Notification Service — Port 8006**
Handles all outgoing communication. Email notifications for transactions, KYC approvals, and refunds. Webhook delivery for merchants with exponential backoff retries when delivery fails.

---

## Key Engineering Concepts Used

**Event Sourcing**
Instead of updating a balance directly, every transaction creates a new event in the Record Service. The current balance is always derived from replaying those events. Nothing is ever overwritten.

**Database Sharding**
The Wallet Service splits users across two shards based on user ID. The Transaction Service splits data across monthly shards. This keeps query performance fast as the data grows.

**Idempotency**
Every transaction carries an idempotency key. If the same request comes in twice, the system returns the original response and does not process it again. This prevents duplicate charges on slow networks.

**Circuit Breakers**
When one service calls another and that service is down, the circuit breaker trips and returns a clean error instead of letting the failure spread. The platform degrades gracefully rather than crashing.

**Distributed Tracing**
Every request gets a trace ID when it enters the system. That ID follows the request across all 7 services so you can see exactly where something failed.

**Process Pattern**
Cross-service transactions like a P2P transfer follow a full process. Each step either completes successfully or causes a compensation action to undo what has already happened.

---

## Tech Stack

**Core**
- Django, Django REST Framework
- PostgreSQL — 7 separate databases with sharding
- Redis — separate queue per service

**Async & Background Tasks**
- Celery and Celery Beat
- Around 10+ background tasks across all services

**Security & Auth**
- JWT with shared signing key across services
- Device fingerprinting and SHA-256 hashing
- KYC verification with tier-based transaction limits

**Patterns**
- Event Sourcing
- Horizontal and time-based database sharding
- Circuit Breakers
- Distributed Tracing
- Idempotency Protection
- Process Pattern for distributed transactions

---

## Project Stats

- 7 independent microservices
- 7 PostgreSQL databases plus Sharded Databases as well
- Around 30+ models across all services
- Around 50+ API endpoints
- Celery background tasks are also present

---

## Local Setup

```bash
# 1. Clone the repository
git clone https://github.com/RehanParveez/pak-remit.git
cd pakremit

# 2. Set up environment variables
cp .env.example .env
# Open .env and fill in your values

# 3. Start all databases and Redis
docker-compose up -d

# 4. For each service, install dependencies and run
cd identity_service
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver 8000

# For each service repeat the steps on its respective port (the port number could simply be increased by one for other services like 8001, 8002, 8003, etc.)
```

---

## Running Tests

```bash
cd identity_service
coverage run --source='.' manage.py test
coverage report
```

---

## Contact

I am open to backend development/engineering related projects work, and
collaborations. See I am actively/currently researching about different projects so if you are interested then we can work together.

- Email: rparveez417@gmail.com
- GitHub: https://github.com/RehanParveez
- LinkedIn: www.linkedin.com/in/rehan-parveez-a66162297