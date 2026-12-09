import json
import os
import subprocess
import tempfile
import unittest

from tests.hooks_home import run_gate

HELD = [
    "bash <<'EOF'\nnpm publish  # it's fine\nEOF",  # a heredoc a shell runs is never data
    "git commit -F - <<'EOF' | sh\nnpm publish\nit's\nEOF",
    "git commit -F - <<'EOF'\nit's\nEOF\nnpm publish",
    "git commit -F - <<'EOF' | sh\nnpm publish\nEOF", "git commit -F - <<'EOF'\nok\nEOF\nnpm publish",
    "bash <<'EOF'\nnpm publish\nEOF",

    'echo "$(npm publish)"', 'echo "`npm publish`"', 'x="$(cd sub && npm publish)"', 'npm "$(echo publish)"',
    "npm $(echo publish)", 'psql -c "$(cat wipe.sql)"', 'psql -c "$(./build-sql)"', "bash -c 'echo \"$(npm publish)\"'",
    "npm publish", "pnpm publish --access public", "cargo publish", "twine upload dist/*",
    "python3 -m twine upload dist/*", "docker push me/app:1", "docker buildx build --push .",
    "gh release create v1.0", "npx wrangler deploy", "wrangler pages deploy out", "kubectl apply -f k8s/",
    "kubectl -n prod rollout restart deploy/api", "helm upgrade api ./chart", "terraform apply -auto-approve",
    "vercel --prod", "netlify deploy --prod", "aws s3 rm s3://bucket/key", "gcloud run deploy api",
    "az group delete -n rg", "rsync -av --delete site/ web:/var/www/", "gh workflow run deploy.yml",
    "firebase deploy", "pulumi up", "npm unpublish pkg@1.0.0",
    "bash -c 'npm publish'", "sh -c \"kubectl delete pod api\"", "eval terraform destroy",
    "echo $(npm publish)", "cd sub && npm publish", "cd sub && npm run release", "true && cargo publish",
    "psql -c 'DROP TABLE users'", "psql -c 'DELETE FROM users'", "psql -c \"UPDATE users SET admin = true\"",
    "mysql -e 'delete from t where 1=1'", "psql -c 'TRUNCATE events'", "psql -c 'ALTER TABLE t DROP COLUMN c'",
    "psql -f migrate.sql", "psql app <<'SQL'\nDROP TABLE users;\nSQL", "cat wipe.sql | psql app",
    "npx prisma migrate reset", "bin/rails db:drop", "python manage.py flush", "redis-cli FLUSHALL",
    "npm run ship", "yarn ship", "make deploy", "npm $WHAT", "$TOOL publish",
    "npm -w pkg publish", "npm --prefix sub publish", "docker --context prod push img",
    "npm publish --dry-run=false", "npm --otp 123456 publish", "cargo --manifest-path x/Cargo.toml publish",
    "npm --loglevel silly publish", "npm --otp 1 --tag beta --registry r publish", "make release", "make ENV=prod",
    "# don't npm publish yet\nnpm publish\n# that's all", "kubectl -n prod \\\n delete pod x", "npm \\\n publish",
    "gh repo create x --public --source=. --push", "gh repo create x --public", "gh repo edit --visibility public",
    "npm publish >/dev/null 2>&1", "(cd /tmp); npm run ship",
    "npm publish # it's ready", "n''pm pub''lish\necho it's", "cat <<'EOF' > >(sh)\ndon't\nnpm publish\nEOF",
    "cat <<E\"O\"F\nit's\nEOF\nnpm publish", "echo ${x:- #foo}; npm publish\n# it's", "cat <<EOF\n`npm publish`\nEOF\necho it's",
    'docker compose exec db psql -c "DROP TABLE users"', "docker exec -u postgres db psql -c 'TRUNCATE t'",
    "docker compose -f dev.yml exec -T db psql < wipe.sql", "cat wipe.sql | docker exec -i db psql",
    "docker exec db bash -c \"psql -c 'DROP TABLE t'\"", "kubectl exec db-0 -- psql -c 'DROP TABLE t'",
    "docker-compose run --rm web python manage.py flush", "bundle exec rails db:drop", "bundle exec rake db:drop",
    "uv run alembic upgrade head", "uv run python manage.py migrate", "uv run python -m twine upload dist/*",
    "poetry run twine upload dist/*", "pnpm exec wrangler deploy", "npm exec -- wrangler deploy", "yarn wrangler deploy",
    "pnpm prisma migrate reset", "npx -p wrangler wrangler deploy", "uvx twine upload dist/*", "uv run $TOOL publish", "bundle exec $TOOL publish",
    "docker compose exec web bundle exec rails db:drop",
    "cat x; python3 <<EOF\nos.system('npm publish')  # it's\nEOF", "psql app <<SQL\n-- don't\nDROP TABLE t;\nSQL",
]
ALLOWED = [
    "git commit -q -F - <<'EOF'\nDon't npm publish or psql DROP TABLE before review\nEOF",  # a commit message is data
    "git commit -q -F - <<'EOF'\nnpm publish\npsql -c 'DROP TABLE users'\nEOF",  # with or without a '

    'docker run -v "$(pwd)":/app img', "docker run -v $(pwd):/app img", 'echo "$(npm test)"',
    'gh pr create --body "$(cat <<\'EOF\'\nnpm publish\nEOF\n)"',
    "npm install", "npm test", "npm publish --dry-run", "kubectl get pods",
    "kubectl apply --dry-run=client -f k8s/", "terraform plan", "helm list", "docker build .",
    "psql -c 'SELECT * FROM users'", "psql -c 'DELETE FROM users WHERE id = 1'",
    "psql -c 'UPDATE users SET a = 1 WHERE id = 2'", "aws s3 ls", "gcloud run services list",
    "rsync -av site/ backup/", "rsync -a --delete site/ backup/", "npm run release", "echo 'npm publish'", "grep -r 'DROP TABLE' docs", "make test", "npm run build",
    "vercel", "git status", "ls -la", "python3 -m pytest", "kubectl logs api", "cat wipe.sql",
    "docker compose exec db psql -c 'SELECT 1'", "docker compose exec web bundle exec rspec", "bundle exec rails server",
    "uv run pytest", "uv run alembic history", "poetry run python manage.py shell", "pnpm exec tsc", "yarn build",
    "docker compose up -d", "docker run --rm -v /a:/var/lib/mysql img", "yarn add wrangler", "kubectl exec web-0 -- ls",
    "echo don't", "ls # it's fine", "npm -w pkg test", "cat > notes.md <<EOF\ndon't forget the tests\nEOF",
]


class AskFirst(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = self.tmp.name
        os.makedirs(os.path.join(self.work, "sub"))
        with open(os.path.join(self.work, "sub", "package.json"), "w") as f:
            json.dump({"scripts": {"release": "cargo publish"}}, f)
        with open(os.path.join(self.work, "package.json"), "w") as f:
            json.dump({"scripts": {"ship": "npm run build && npx wrangler deploy", "build": "tsc"}}, f)
        with open(os.path.join(self.work, "Makefile"), "w") as f:
            f.write("deploy:\n\t@kubectl apply -f k8s/\n\ntest:\n\tpytest\n\n"
                    "release: build publish\n\nbuild:\n\techo build\n\npublish:\n\tnpm publish\n")
        with open(os.path.join(self.work, "migrate.sql"), "w") as f:
            f.write("BEGIN;\nTRUNCATE audit_log;\nCOMMIT;\n")
        with open(os.path.join(self.work, "wipe.sql"), "w") as f:
            f.write("DROP TABLE users;\n")

    def tearDown(self):
        self.tmp.cleanup()

    def decision(self, command, cwd=None, *pieces):
        p = run_gate(command, *(pieces or ("ask-first",)), cwd=cwd or self.work)
        out = json.loads(p.stdout)["hookSpecificOutput"] if p.stdout.strip() else {}
        return p.returncode, out.get("permissionDecision"), out

    def test_holds_what_is_hard_to_take_back(self):
        for command in HELD:
            with self.subTest(command=command):
                code, decision, out = self.decision(command)
                self.assertEqual((code, decision), (0, "ask"), command)
                self.assertIn("power-kit ask-first:", out["permissionDecisionReason"])

    def test_lets_everyday_commands_through(self):
        for command in ALLOWED:
            with self.subTest(command=command):
                self.assertEqual(self.decision(command)[:2], (0, None), command)

    def test_reason_names_what_and_why(self):
        _, _, out = self.decision("npm run ship")
        self.assertIn("npm run ship, which runs wrangler deploy (deploy)", out["permissionDecisionReason"])
        self.assertIn("power-kit disable ask-first", out["permissionDecisionReason"])


class AskFirstPush(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.remote = os.path.join(self.tmp.name, "remote.git")
        self.repo = os.path.join(self.tmp.name, "repo")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("remote", "add", "origin", self.remote)
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("a\n")
        self.git("add", ".")
        self.git("commit", "-qm", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-C", self.repo, "-c", "user.email=t@t", "-c", "user.name=t",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    def decision(self, command, *pieces):
        p = run_gate(command, *(pieces or ("ask-first",)), cwd=self.repo)
        out = json.loads(p.stdout)["hookSpecificOutput"] if p.stdout.strip() else {}
        return p.returncode, out.get("permissionDecision")

    def test_push_to_a_protected_branch_is_held(self):
        for command in ["git push origin main", "git push", "git push origin HEAD:main", "git push --all origin",
                        "git -C . push origin master", "git push origin main # it's done"]:
            with self.subTest(command=command):
                self.assertEqual(self.decision(command), (0, "ask"))

    def test_push_to_a_feature_branch_goes_through(self):
        self.git("switch", "-qc", "feature")
        for command in ["git push origin feature", "git push -u origin feature", "git push"]:
            with self.subTest(command=command):
                self.assertEqual(self.decision(command), (0, None))

    def test_a_cd_or_checkout_never_hides_a_protected_push(self):
        self.git("switch", "-qc", "feature")
        for command in ["(cd /tmp && ls); git push origin main", "cd /tmp && cd - && git push origin main",
                        'cd "$X" && git push', "git checkout main && git push", "git push origin 'refs/heads/*'",
                        "B=main; git push origin HEAD:$B",
                        "git commit -m \"Fix\n\nCloses #12\"\ngit push origin main\ngh pr comment 12 --body \"x\n\nSee #12\""]:
            with self.subTest(command=command):
                self.assertEqual(self.decision(command), (0, "ask"))

    def test_stash_push_and_dry_run_push_go_through(self):
        for command in ["git stash push -m wip", "git push --dry-run origin main", "git push -n origin main"]:
            with self.subTest(command=command):
                self.assertEqual(self.decision(command), (0, None))

    def test_feature_branch_that_pushes_to_main_is_held(self):
        self.git("switch", "-qc", "feature")
        self.git("config", "branch.feature.remote", "origin")
        self.git("config", "branch.feature.merge", "refs/heads/main")
        self.git("config", "push.default", "upstream")
        self.assertEqual(self.decision("git push"), (0, "ask"))

    def test_push_through_a_git_alias_is_held(self):
        self.git("config", "alias.p", "push")
        self.assertEqual(self.decision("git p origin main"), (0, "ask"))

    def test_configured_protected_branch_is_held(self):
        self.git("config", "powerkit.protectedBranches", "release")
        self.assertEqual(self.decision("git push origin HEAD:release"), (0, "ask"))

    def test_a_block_beats_a_hold(self):
        code, decision = self.decision("git push --force origin main", "guard-push", "ask-first")
        self.assertEqual(code, 2)
        self.assertIsNone(decision)

    def test_hold_and_undo_note_travel_together(self):
        p = run_gate("git push origin main", "ask-first", "undo", cwd=self.repo,
                     env=dict(os.environ, POWER_KIT_UNDO_DIR=os.path.join(self.tmp.name, "store")))
        out = json.loads(p.stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "ask")


if __name__ == "__main__":
    unittest.main()
