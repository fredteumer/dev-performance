# 👥 roster/

Only the templates live here: copy `roster.example.csv` to `<data home>/roster.csv`
(`devperf setup doctor` shows the data home; `DEVPERF_ROSTER` overrides the path) and fill it in.
Then `devperf roster import`.

📚 `repos.example.txt` is the template for the optional repo scope file, `<data home>/repos.txt`
(`DEVPERF_REPOS_FILE` overrides the path), which limits pulls to the repos it lists.
`devperf repos scope --from-roster` creates and fills it from the repos roster people work in.

🔒 Anything else in this folder is gitignored.
