CREATE DATABASE labsatyale_analytics;
\connect labsatyale_analytics
\i /docker-entrypoint-initdb.d/schemas/analytics.sql
