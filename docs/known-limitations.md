# Known limitations

- **Synthetic data, self-written questions.** The warehouse is generated and the 100 questions were
  written by the planner's author. The test split was held out and run once, but its phrasing is still
  closer to the dev split than real users' phrasing would be. Expect lower accuracy on real traffic.
- **The rule planner fails on unseen phrasing.** On the test set it refused "signed up", "new customer
  signups", "spend" and "brought in", and it read "top 3 coffee products" as a single total instead of a
  ranking by product (the one wrong answer). These are reported, not patched, to keep the test numbers
  honest. The Claude planner is the intended production path for open-ended phrasing.
- **Claude planner numbers are not published yet.** Running the evaluation through Claude costs money
  per run, so it has not been run for the committed report.
- **The semantic layer is the ceiling.** No comparisons across periods ("vs last year", growth rates),
  no cohorts, no percentiles, no cost or margin data. Each is a catalog change, not a model change.
- **One database, one tenant.** There is no authentication or per-user row-level security; the guard
  protects the database, not one user's data from another. Add auth and tenant filters in the compiler
  before exposing this to more than one customer.
- **In-memory checkpointer.** Paused approvals are lost when the server restarts. Use `SqliteSaver` or
  `PostgresSaver` for anything long-lived.
- **Ties in rankings.** "Top N" uses `ORDER BY metric LIMIT N`. With equal values the row chosen at the
  boundary is not defined.
- **SQLite only.** The guard's runtime layer relies on SQLite's authorizer. On PostgreSQL the equivalent
  is a read-only role with `SELECT` on the allow-listed tables only, plus `statement_timeout`.
