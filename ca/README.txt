This folder must stay in the repo (the Dockerfile copies it).
The deploy puts the server's trusted certificates here as host-ca-bundle.crt before each build,
so the Docker build and the app trust the same certificates as the server itself.