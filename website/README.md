# The website: wizarr.dev

Static files in `public/`, and one small script, `src/index.js`. The script stores the answers of the form on [/cloud](https://wizarr.dev/cloud) in a Cloudflare D1 database.

Cloudflare builds the site from `main`: each merge that changes `website/` goes live. `package.json` sets the wrangler version for the build and for you.

```bash
cd website
npm ci
npm run dev   # http://localhost:8787, with a local database
npm test      # the script, with a local database
```

## The answers of /cloud

Run these commands in `website/`. The first time, run `npx wrangler login`.

Count the answers:

```bash
npx wrangler d1 execute wizarr-cloud-interest --remote --command "SELECT answer, source, COUNT(*) AS answers FROM answers GROUP BY answer, source ORDER BY answer, source"
```

List the emails:

```bash
npx wrangler d1 execute wizarr-cloud-interest --remote --command "SELECT email, answer, created FROM answers WHERE email IS NOT NULL ORDER BY created"
```

Read everything, with the free text:

```bash
npx wrangler d1 execute wizarr-cloud-interest --remote --command "SELECT * FROM answers ORDER BY created"
```

`source` is the `?from=` of the link: `setup`, `whats-new` or `site`. All other links count as `other`. The table exists after the first answer.

### Delete one person

Write the email in lower case:

```bash
npx wrangler d1 execute wizarr-cloud-interest --remote --command "DELETE FROM answers WHERE email = 'name@example.com'"
```

The answer `No` has no email, so nobody can find the row of one person.

Cloudflare can restore a D1 database to an earlier minute ([Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/)): 7 days back on the free plan, 30 days on the paid plan. After that time, the deleted row is also gone from there.

## End the test

1. In `public/cloud.html`, replace the form, from `<form` to `</form>`, with this text, and remove the line of `cloud.js` and the button "Answer the question":

   ```html
   <div class="ask" id="question">
     <h2>The test is over.</h2>
     <p>Thank you for all the answers. The form is gone, and nobody can send a new answer.</p>
   </div>
   ```

2. In `wrangler.jsonc`, remove `main`, `binding` and `run_worker_first` in `assets`, `d1_databases` and `ratelimits`.
3. In `public/_headers`, remove the rule for `/cloud`.
4. Delete `src/`, `test/`, `public/assets/cloud.js`, and the `test` script in `package.json`.
5. Merge, and look at https://wizarr.dev/cloud.
6. Save the answers that you need, then delete the database with all answers:

   ```bash
   npx wrangler d1 delete wizarr-cloud-interest
   ```
