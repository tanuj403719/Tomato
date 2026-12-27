-- Creates the user and the database of our programs.
--
-- PostgreSQL runs this file once: at the very first start, while its volume is still empty.
-- Its administrator "postgres" may do everything, even run programs on the server. Our programs
-- do not need that, so they get a user of their own, who may only change this one database.

\getenv password POSTGRES_PASSWORD
CREATE ROLE tomato LOGIN PASSWORD :'password';
CREATE DATABASE tomato_live OWNER tomato;

-- Without a password, nobody can sign in as administrator over the network. It remains possible
-- from within the container: docker compose exec postgres psql -U postgres
ALTER ROLE postgres PASSWORD NULL;
