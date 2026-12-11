cmake_minimum_required(VERSION 3.16)
project(ddspa_h10_fastdds LANGUAGES CXX)

find_package(fastrtps 2.11 REQUIRED)
find_package(fastcdr REQUIRED)
find_package(Threads REQUIRED)

# One source, two builds. h10_endpoint_ddspa is the H9 endpoint (report fields
# in the data type, report check and treatment check at the consumer).
# h10_endpoint_plain is the baseline: the same workload and treatment without
# the report fields and without the checks.
add_executable(h10_endpoint_ddspa
    h10_dds_endpoint.cpp
    H9Sample.cxx
    H9SamplePubSubTypes.cxx
)
add_executable(h10_endpoint_plain
    h10_dds_endpoint.cpp
    H10Plain.cxx
    H10PlainPubSubTypes.cxx
)
target_compile_definitions(h10_endpoint_plain PRIVATE H10_PLAIN=1)
foreach(target h10_endpoint_ddspa h10_endpoint_plain)
    target_compile_features(${target} PRIVATE cxx_std_17)
    target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic)
    target_link_libraries(${target} PRIVATE fastrtps fastcdr Threads::Threads)
endforeach()
