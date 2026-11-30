# Deploy Hestia on Render and Neon

Use branch `hestia-render-neon` and the `render.yaml` Blueprint. It provisions
one free web service in Ohio. Neon holds the data, and Render collects static
assets, runs Django migrations, and starts Gunicorn. The Blueprint generates
`SECRET_KEY` and keeps deploys manual so the pilot runs a reviewed commit.

1. In Neon, create a dedicated pilot project in the AWS US East (Ohio) region
   if available. In **Connect**, select the pilot database and copy its pooled
   PostgreSQL connection string, including SSL parameters.
2. In Render, choose **New → Blueprint**, connect the Hestia GitHub repository,
   and select branch `hestia-render-neon`. Use the Neon connection string for
   the required `DATABASE_URL` secret. Keep the connection string in the provider
   dashboards, outside the repository.
3. After the deploy is live, open the HTTPS URL. Before onboarding pilot users,
   configure an SMTP relay with STARTTLS on port 2525 in Render. Set
   `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`,
   `EMAIL_USE_TLS`, and a verified `DEFAULT_FROM_EMAIL`. Signup opens once
   mail is configured, and new accounts require email verification. Verify
   signup and household invitations with test addresses before sharing the link.

The hosted build uses a lean dependency set. Local model inference and scheduled
push delivery are outside this configuration. The core household, receipt,
shopping, expense, inventory, and calendar screens use the same Django code
and PostgreSQL migrations as the rest of the app.

Use the local development settings for SQLite. Render requires a separate
PostgreSQL database and HTTPS. Free Render services may sleep; an always-on plan
can be selected later through Render if approved.
