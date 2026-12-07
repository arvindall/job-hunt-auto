# Project Inventory

## Backend
### 1) Order Event Pipeline
**Domain:** Event-driven backend / data platform
**Role shape:** Senior engineer, owned design and delivery
**Technologies:** Go, Kafka, PostgreSQL, SQL (window functions, CTEs), AWS
**Core facts:**
- Designed an order-event pipeline processing 4.5M events per day.
- Cut consumer lag from 12 minutes to under 30 seconds.
- Kept 99.9% availability over 18 months.

**Use when JD asks for:**
- Kubernetes
- event-driven systems
- stream processing

### 2) Internal CLI Toolkit
**Domain:** Developer tooling
**Technologies:** Python, Click
**Core facts:**
- Built a CLI used by 40 engineers to scaffold services.

**Review notes:**
- The parser does not recognise this label, so these lines are skipped.

## Data
### 3) Reporting Warehouse
**Technologies:** Snowflake, dbt
**Core facts:**
- Migrated 60 reports from spreadsheets to dbt models.

## Interview Themes
- Ownership under ambiguity
- Cross-team influence
