# The local egress proxy for per-run sandboxes. See proxy.py.
#
#   docker build -t mh-egress-proxy:dev samples/temporal-run-task/egress-proxy

FROM python:3.12.16-alpine@sha256:f78d4aeebc7903c6a445e7480e2d765dc0f67e6d235564e66f1f556172e60612
# The upgrade adds Alpine's security fixes released since the base image was built. The tag names no Alpine
# release, so Dependabot's weekly update (.github/dependabot.yml) also brings a newer Alpine when one is out.
RUN apk upgrade --no-cache
WORKDIR /app
COPY proxy.py .
USER nobody
EXPOSE 3128 8091
CMD ["python", "-u", "proxy.py"]
