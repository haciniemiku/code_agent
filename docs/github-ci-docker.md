# GitHub, CI/CD, and Docker

## Push this repository to GitHub

Create an empty GitHub repository first, then run:

```powershell
git remote add origin https://github.com/<your-user>/<your-repo>.git
git branch -M main
git push -u origin main
```

If the remote already exists:

```powershell
git remote set-url origin https://github.com/<your-user>/<your-repo>.git
git push -u origin main
```

Use SSH instead if your GitHub account is configured for SSH:

```powershell
git remote add origin git@github.com:<your-user>/<your-repo>.git
git push -u origin main
```

## CI

`.github/workflows/ci.yml` runs on pushes and pull requests to `main` or `master`.
It installs the package on Python 3.10, 3.11, and 3.12, runs:

```bash
python -m pytest -q
```

It also verifies that the Docker image can be built.

## Docker

Build the image locally:

```powershell
docker build -t agent-runtime-lab .
```

Run the terminal app against the current folder:

```powershell
docker run --rm -it -v "${PWD}:/workspace" agent-runtime-lab
```

Pass environment variables when you need a real model provider:

```powershell
docker run --rm -it `
  -v "${PWD}:/workspace" `
  -e DEEPSEEK_API_KEY="$env:DEEPSEEK_API_KEY" `
  -e DEEPSEEK_API_MODEL="deepseek-v4-pro" `
  agent-runtime-lab
```

## Docker publish

`.github/workflows/docker-publish.yml` publishes to GitHub Container Registry.
It runs when you push a version tag like:

```powershell
git tag v0.1.0
git push origin v0.1.0
```

The image will be published under:

```text
ghcr.io/<your-user>/<your-repo>:v0.1.0
```

You can also run the publish workflow manually from the GitHub Actions tab.
