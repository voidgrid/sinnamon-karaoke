# Standalone prototype: whisper.cpp built with SYCL support for Intel Arc (Battlemage/B580).
# Built independently from upstream ggml-org/whisper.cpp and the Kobuk-team driver PPA -
# not derived from any other project's image.
ARG ONEAPI_VERSION=2025.3.3-0-devel-ubuntu24.04
ARG WHISPER_CPP_REF=v1.9.1

FROM intel/deep-learning-essentials:${ONEAPI_VERSION} AS build
ARG WHISPER_CPP_REF
WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends build-essential cmake git ca-certificates && \
    rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch ${WHISPER_CPP_REF} https://github.com/ggml-org/whisper.cpp.git .

ARG GGML_SYCL_F16=OFF
RUN if [ "${GGML_SYCL_F16}" = "ON" ]; then OPT_SYCL_F16="-DGGML_SYCL_F16=ON"; else OPT_SYCL_F16=""; fi && \
    cmake -B build -DGGML_SYCL=ON -DCMAKE_C_COMPILER=icx -DCMAKE_CXX_COMPILER=icpx -DCMAKE_BUILD_TYPE=Release ${OPT_SYCL_F16} && \
    cmake --build build --config Release -j"$(nproc)"

FROM intel/deep-learning-essentials:${ONEAPI_VERSION} AS runtime
WORKDIR /app

# Kobuk-team PPA: Battlemage (Arc B580) GPU compute driver packages.
# Package names verified against the PPA's published binaries for Ubuntu noble/amd64
# (intel-opencl-icd, libze-intel-gpu1) - same PPA the rest of this host's stacks use.
RUN apt-get update && \
    apt-get install -y --no-install-recommends software-properties-common gpg-agent curl && \
    add-apt-repository -y ppa:kobuk-team/intel-graphics && \
    apt-get update && \
    apt-get install -y --no-install-recommends intel-opencl-icd libze-intel-gpu1 clinfo && \
    apt-get purge -y software-properties-common gpg-agent && \
    apt-get autoremove -y && \
    rm -rf /var/lib/apt/lists/*

COPY --from=build /app/build /app/build
COPY --from=build /app/models/download-ggml-model.sh /app/models/download-ggml-model.sh

ENV PATH=/app/build/bin:$PATH
ENV LD_LIBRARY_PATH=/app/build/bin:$LD_LIBRARY_PATH

ENTRYPOINT ["bash", "-c"]
