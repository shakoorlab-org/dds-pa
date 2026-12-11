cmake_minimum_required(VERSION 3.16)
project(ddspa_h9_fastdds LANGUAGES CXX)

find_package(fastrtps 2.11 REQUIRED)
find_package(fastcdr REQUIRED)
find_package(Threads REQUIRED)

add_executable(h9_dds_endpoint
    h9_dds_endpoint.cpp
    H9Sample.cxx
    H9SamplePubSubTypes.cxx
)
target_compile_features(h9_dds_endpoint PRIVATE cxx_std_17)
target_compile_options(h9_dds_endpoint PRIVATE -Wall -Wextra -Wpedantic)
target_link_libraries(h9_dds_endpoint PRIVATE fastrtps fastcdr Threads::Threads)
