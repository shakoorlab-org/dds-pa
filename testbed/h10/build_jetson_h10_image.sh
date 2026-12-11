#!/bin/sh
set -eu

# Build the ARM64 H10 endpoint image on the Jetson (Docker 19.03, Linux 4.9).
#
# Same method as build_jetson_h9_image.sh. The base is the pinned H6 image,
# which already holds Fast DDS 2.11.2+ds-6.1build3, cmake and the compiler.
# The H6 image is only read: this script creates a new tag,
# ddspa-h10-fastdds:2.11.2, and never retags or modifies another image.
# The image holds two binaries, /build-h10/h10_endpoint_ddspa and
# /build-h10/h10_endpoint_plain. The runner names one as the entrypoint.
#
# Run as root from the directory holding the H10 sources. Holds the shared
# build lock /tmp/ddspa-build.lock unless H10_BUILD_LOCK_HELD=1.

builder_name="ddspa-h10-builder"
base_image="ddspa-h6-fastdds:2.11.2"
image_name="ddspa-h10-fastdds:2.11.2"
lock="/tmp/ddspa-build.lock"

if [ "${H10_BUILD_LOCK_HELD:-0}" != "1" ]; then
    until mkdir "${lock}" 2>/dev/null; do
        echo "build lock held: $(cat "${lock}/owner" 2>/dev/null || echo unknown); retrying in 30 s" >&2
        sleep 30
    done
    echo "H10 $(date -u +%Y-%m-%dT%H:%M:%SZ) docker build ${image_name}" > "${lock}/owner"
    trap 'rm -rf "${lock}"' EXIT INT TERM
fi

if docker container inspect "${builder_name}" >/dev/null 2>&1; then
    echo "Refusing to replace existing container: ${builder_name}" >&2
    exit 1
fi
if docker image inspect "${image_name}" >/dev/null 2>&1; then
    echo "Refusing to replace existing image: ${image_name}" >&2
    exit 1
fi

docker create \
    --name "${builder_name}" \
    --security-opt seccomp=unconfined \
    --entrypoint sh \
    "${base_image}" \
    -c 'cmake -S /src-h10 -B /build-h10 -DCMAKE_BUILD_TYPE=Release && cmake --build /build-h10 --parallel 2'

docker cp . "${builder_name}:/src-h10"
docker start -a "${builder_name}"

exit_code="$(docker inspect -f '{{.State.ExitCode}}' "${builder_name}")"
if [ "${exit_code}" -ne 0 ]; then
    echo "Build failed; retained ${builder_name} for inspection" >&2
    exit "${exit_code}"
fi

docker commit \
    --change 'ENTRYPOINT ["/build-h10/h10_endpoint_ddspa"]' \
    --change 'CMD []' \
    "${builder_name}" "${image_name}"
docker rm "${builder_name}"

echo "Built ${image_name}"
