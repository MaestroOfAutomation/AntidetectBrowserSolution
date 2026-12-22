#!/usr/bin/env bash
# Containers of one volume: a second one next to a running one, one that is killed with an open profile, one
# that is stopped with it. The next container opens the profile.
# bash tests/upgrade_container.sh antidetect-browser-solution:dev
set -euo pipefail

image="$1"
volume="$(docker volume create)"

cleanup() {
    local id
    for id in $(docker ps --all --quiet --filter "volume=$volume"); do
        docker rm --force "$id" > /dev/null
    done
    docker volume rm "$volume" > /dev/null
}
trap cleanup EXIT

start_container() {
    local id
    id="$(docker run --detach --shm-size 1g --publish "127.0.0.1:$1:8188" --volume "$volume:/data" "$image")"
    curl --silent --fail --output /dev/null --retry 30 --retry-delay 1 --retry-all-errors \
        "http://127.0.0.1:$1/api/profiles" && echo "$id"
}

start_profile() {
    curl --silent --request POST "http://127.0.0.1:$1/api/profiles/Shop/start" | tee started.json
    echo
    grep --quiet "$2" started.json
}

cd "$(mktemp -d)"
first="$(start_container 8199)"
curl --silent --fail --output /dev/null --header 'Content-Type: application/json' --data '{"name": "Shop"}' \
    http://127.0.0.1:8199/api/profiles
start_profile 8199 '"status":"running"'
second="$(start_container 8198)"
start_profile 8198 "docker stop ${first:0:12}"
echo 'OK: a second container leaves an open profile alone'

docker kill "$first" > /dev/null
start_profile 8198 '"status":"running"'
echo 'OK: the profile of a killed container opens'

docker stop "$second" > /dev/null
[ "$(docker inspect --format '{{.State.ExitCode}}' "$second")" -eq 0 ]
docker cp "$second:/data/profiles" . > /dev/null
[ -z "$(find profiles -name SingletonLock)" ]
start_container 8199 > /dev/null
start_profile 8199 '"status":"running"'
echo 'OK: docker stop closes the browsers'
