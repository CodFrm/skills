# Scan an existing project

Use tracked content and ecosystem-relevant commands.

## 1. Project shape and commands

```bash
git ls-files | wc -l
git ls-files | sed 's|/.*||' | sort | uniq -c | sort -rn | head -15
ls package.json go.mod Cargo.toml pyproject.toml pom.xml 2>/dev/null
ls pnpm-lock.yaml package-lock.json yarn.lock 2>/dev/null
[ -f package.json ] && node -e "console.log(Object.keys(require('./package.json').scripts||{}).join('\n'))"
[ -f Makefile ] && grep -E '^[a-z][a-z0-9_:-]*:' Makefile | cut -d: -f1
```

## 2. Existing constraints and doc drift

```bash
git ls-files | grep -iE '^(AGENTS|CLAUDE|CONTRIBUTING|README)\.md$|^docs/|^\.github/.*\.md$'
git ls-files AGENTS.md CLAUDE.md 'docs/*.md' | xargs wc -l
```

Check whether CLAUDE.md duplicates AGENTS.md. Count broken links and documented identifiers absent from non-Markdown tracked code.

## 3. Repeated implementations

Count with `| wc -l` (matching lines, not occurrences) or `-l` (files); inspect samples before reporting scale:

```bash
git grep -nE '#[0-9a-fA-F]{3,8}\b' -- '*.tsx' '*.jsx' '*.css' '*.vue'
git grep -n 'console\.log(' -- '*.ts' '*.tsx' '*.js'
git grep -nE '\bfmt\.Print|"log"' -- '*.go'
git grep -nE '\bprint\(' -- '*.py'
git grep -lniE 'logger|notify|toast|formatDate' -- 'lib/*' '*/lib/*' 'pkg/*' '*/pkg/*' 'utils/*' '*/utils/*'
```

Size each recommendation by [the existing-violations table](lint-harness.md#existing-violations).

## 4. Recurring failures

```bash
git log --oneline --grep='fix' -i -200
git log --format= --name-only -300 | grep -v '^$' | sort | uniq -c | sort -rn | head -15
git log --oneline -300 | grep -icE 'revert|hotfix'
```

Group repeated fix classes and repaired files; rank them above generic recommendations.

## 5. Tests

```bash
git ls-files | grep -cE '\.(test|spec)\.[jt]sx?$|_test\.go$|test_.*\.py$'
git ls-files | grep -E '\.(test|spec)\.|_test\.go$' | head -10
git grep -lnE 'expect\(mock[A-Za-z]*\)\.toHaveBeenCalled\(\)$' -- '*.test.*'
```

Treat suspicious patterns as sampling leads. Record runner, naming/location, low-value signals, and shared mocks.

## 6. E2E and verification

```bash
ls -d e2e tests/e2e cypress playwright 2>/dev/null
git ls-files | grep -E '^e2e/' | head -20
git ls-files 'playwright*.config.*' | xargs grep -n 'testIgnore\|testDir'
git check-ignore -v e2e/scratch/x .env .dev-kit/x
```

Record runtime form, mechanical smoke/scratch separation, and the real-runtime evidence path.

## 7. Gates

```bash
ls -d .github/workflows .gitlab-ci.yml .circleci 2>/dev/null
git ls-files '.github/workflows/*' | xargs grep -hE '^\s+(- )?(run|uses):' | head -20
ls .husky 2>/dev/null && sed -n '1,80p' .husky/pre-commit 2>/dev/null
```

Record whether CI uses local commands and blocks merges.

## 8. Observability

```bash
git grep -lE 'zap\.|logrus|slog\.|winston|pino|getLogger' -- '*.go' '*.ts' '*.py'
git ls-files | grep -iE '(logger|logging)\.(go|ts|py)$|pkg/logger|lib/logger'
git grep -nE '(logger|log)\.(Info|Warn|Error|info|warn|error)\(' | head -20
git grep -lE 'prometheus|opentelemetry|otel' | head
```

Identify the project wrapper, call shape, bypasses, and existing metrics/tracing infrastructure.

## Convert scan to decisions

Create a recommendation row only when evidence changes an action. Include action, quantified evidence, and cost; retain raw samples for verification.
