import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))
from shellparse import SECRETS, expand_home, operands, past_double, past_single, redact, segments  # noqa: E402


def quoted_substitutions(text):
    found, i = [], 0
    while i < len(text):
        if text[i] == "'":
            i = past_single(text, i)
        elif text[i] == '"':
            i = past_double(text, i + 1, found)
        else:
            i += 2 if text[i] == "\\" else 1
    return found


class Parse(unittest.TestCase):
    def test_operands_after_double_dash(self):
        self.assertEqual(operands(["-rf", "--", "-x", "y", "--"]), ["-x", "y", "--"])
        self.assertEqual(operands(["-"]), ["-"])

    def test_newline_splits_but_quoted_newline_stays(self):
        self.assertEqual(segments("ls\nrm x"), [["ls"], ["rm", "x"]])
        self.assertEqual(segments("git commit -m 'a\nb'"), [["git", "commit", "-m", "a\nb"]])

    def test_prefixes_dropped_and_shells_unwrapped(self):
        self.assertEqual(segments("sudo FOO=1 rm a; bash -c 'rm b'"),
                         [["rm", "a"], ["bash", "-c", "rm b"], ["rm", "b"]])

    def test_substitutions_in_double_quotes(self):
        for text, want in {
                'echo "$(rm a)"': ["rm a"], 'echo "`rm a`"': ["rm a"], "echo '$(rm a)'": [], "echo '\"$(rm a)\"'": [], 'echo "\\$(rm a)"': [],
                'echo "\\`rm a\\`"': [], 'x="${y:-$(rm a)}"': ["rm a"], 'echo "$(cd "/x y" && rm a)"': ['cd "/x y" && rm a'],
                'echo "$(b "c)" && rm a)"': ['b "c)" && rm a'], 'echo "$(b "$(c "d e")" f)"': ['b "$(c "d e")" f'],
                'echo "$(a; (b); rm c)"': ["a; (b); rm c"], 'echo "$(a # it\'s )\nrm b)"': ["a # it's )\nrm b"],
                'echo "$(cat <<EOF\n)\"\nEOF\nrm a)"': ['cat <<EOF\n)"\nEOF\nrm a'],
                "echo $'it\\'s' \"$(rm a)\"": ["rm a"], 'echo "$(a)" "$(b)"': ["a", "b"],
                'echo "`echo \\`rm a\\``"': ["echo `rm a`"]}.items():
            with self.subTest(text=text):
                self.assertEqual(quoted_substitutions(text), want)
        for text in ['echo "$(case x in x) rm a;; esac)"', 'echo "$(rm a"', 'echo "`rm a"', 'echo "$(cat <<EOF\nrm a)"']:
            with self.subTest(text=text):
                self.assertRaises(ValueError, quoted_substitutions, text)

    def test_redact_masks_named_secrets(self):
        cases = {"TOKEN=abc123opaque ./deploy.sh": "TOKEN=[redacted] ./deploy.sh",
                 "export DB_PASSWORD='hunter2'": "export DB_PASSWORD=[redacted]",
                 "curl -H 'Authorization: Bearer xyz.abc' url": "curl -H 'Authorization: Bearer [redacted]' url",
                 "mysql --password=s3cret db": "mysql --password=[redacted] db",
                 "tool --token tok123 run": "tool --token [redacted] run",
                 "curl -H 'Authorization: Basic YWJjOmRlZg==' url": "curl -H 'Authorization: Basic [redacted]' url",
                 "curl -u admin:hunter2 https://x": "curl -u admin:[redacted] https://x",
                 "git clone https://tok:abc@host/r": "git clone https://tok:[redacted]@host/r",
                 "mysql -phunter2 db": "mysql -p[redacted] db",
                 "rm -rf build": "rm -rf build"}
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(redact(raw), want)

    def test_expand_home(self):
        for w in ("~", "$HOME", "${HOME}"):
            self.assertEqual(expand_home(w + "/x", "/h"), "/h/x")
        self.assertEqual(expand_home("~other/x", "/h"), "~other/x")


# Built by concatenation so no scanner (this kit's included) takes the test file for a leak.
MUST_CATCH = {
    "private key": "-----BEGIN RSA " + "PRIVATE KEY-----",
    "AWS access key": "AS" + "IA" + "Q" * 16,
    "GitHub token": "gh" + "r_" + "a1" * 18,
    "GitLab token": "gl" + "pat-" + "x" * 20,
    "Anthropic key": "sk-" + "ant-api03-" + "z" * 30,
    "OpenAI key": "sk-" + "svcacct-" + "q" * 40,
    "Slack token": "xo" + "xe-" + "1" * 12,
    "Slack webhook": "https://hooks.slack.com/services/" + "T0123ABCD/B0123ABCD/" + "a" * 24,
    "Discord webhook": "https://discord.com/api/webhooks/" + "123456789/" + "b" * 40,
    "Google API key": "AI" + "za" + "c" * 35,
    "Google OAuth secret": "GO" + "CSPX-" + "d" * 28,
    "Stripe live key": "sk" + "_live_" + "e" * 24,
    "npm token": "np" + "m_" + "f" * 36,
    "PyPI token": "py" + "pi-AgEIcHlwaS5vcmc" + "g" * 60,
    "SendGrid key": "SG" + "." + "h" * 22 + "." + "i" * 43,
    "Hugging Face token": "h" + "f_" + "j" * 34,
    "Shopify token": "sh" + "pat_" + "a" * 32,
    "DigitalOcean token": "do" + "p_v1_" + "b" * 64,
    "Databricks token": "da" + "pi" + "c" * 32,
    "Telegram bot token": "1234567890:" + "AA" + "k" * 33,
    "Azure storage key": "AccountKey=" + "l" * 86 + "==",
    "database URL with a password": "postgres://app:" + "Tr0ub4dor-x9@db.internal/prod",
}
MUST_PASS = [
    "sk" + "_test_" + "e" * 24,  # Stripe test keys are not live credentials
    "postgres://user:" + "password@localhost/db",
    "postgres://user:" + "${DB_PASSWORD}@localhost/db",
    "mysql://root:" + "<password>@127.0.0.1/app",
    "redis://localhost:6379/0",
    "AKIA" + "IOSFODNN7",  # too short
    "commit 4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    "uuid 123e4567-e89b-12d3-a456-426614174000",
    "sha256:" + "a" * 64,
    "https://hooks.slack.com/services/YOUR/WEBHOOK/URL",
    "ghp_your_token_here",
    "sk-...",
]


class SecretPatterns(unittest.TestCase):
    def test_each_kind_is_caught_and_named(self):
        self.assertEqual(set(MUST_CATCH), {label for label, _ in SECRETS})
        for label, value in MUST_CATCH.items():
            with self.subTest(label=label):
                hits = [lab for lab, pat in SECRETS if pat.search(f"config = '{value}'")]
                self.assertIn(label, hits)

    def test_near_misses_pass(self):
        for value in MUST_PASS:
            with self.subTest(value=value):
                self.assertEqual([lab for lab, pat in SECRETS if pat.search(value)], [])

    def test_redact_masks_every_kind(self):
        for label, value in MUST_CATCH.items():
            with self.subTest(label=label):
                self.assertNotIn(value, redact(f"run --flag {value} now"))


if __name__ == "__main__":
    unittest.main()
