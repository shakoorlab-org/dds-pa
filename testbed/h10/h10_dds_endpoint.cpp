// H10: cost of the report and of the receiver checks under a matched workload.
// Protocol: testbed/H10_PROTOCOL.md. This file is the H9 endpoint with three
// changes and no other: (1) built with -DH10_PLAIN it uses the data type
// H10Plain, which lacks the seven report fields, sends no end record, and its
// consumer runs no check and loads no table; (2) H10_QUIET=1 turns off the
// per-sample log lines in either build; (3) each role logs its processor time
// and peak resident memory before it exits. The publisher classifies every
// sample and executes the same treatment in both builds.
//
// Original header of the H9 endpoint follows.
// H9: auditable matching under a policy update, a digest/table mismatch, and
// execution faults. Protocol: testbed/H9_PROTOCOL.md.
//
// One binary, two roles, stock Fast DDS 2.11.2, domain 89:
//
//   publisher  TS-7970. Loads a policy table (32768 LE u16 words exported by
//              `paqos export`) and, separately, the identifiers it advertises.
//              For every source sample it looks up the treatment codeword and
//              executes the observable part of it: admission, downsampling
//              (keep source samples whose sequence number is a multiple of
//              2^d), redundancy (r extra copies) and reliability (a reliable or
//              a best-effort writer). Each carried sample reports the
//              descriptor, the tier, the codeword and the number of source
//              samples withheld since the previous carried sample.
//   consumer   Jetson. Holds its own table and identifiers. Agreement is
//              decided by one of four mechanisms (H9_MATCH), then every
//              delivered sample is checked against the local table (report
//              check) and against what the receiver can observe of its
//              treatment (treatment check).
//
// Carriers of agreement:
//   partition  band fingerprints are DDS partition names, so stock endpoint
//              matching refuses a band whose fingerprint differs
//   userdata   64-byte digest in participant USER_DATA, readers created only
//              for agreed bands (the H3 carrier)
//   root       whole-policy identifier in USER_DATA, all or nothing
//   none       no policy comparison (plain per-topic request/offered QoS)
//
// All timestamps are the local steady clock. No cross-host time is compared.
// Derived from testbed/h3_fastdds/h3_dds_endpoint.cpp (unchanged, hash pinned).

#ifdef H10_PLAIN
#include "H10Plain.h"
#include "H10PlainPubSubTypes.h"
#else
#include "H9Sample.h"
#include "H9SamplePubSubTypes.h"
#endif

#include <fastdds/dds/core/status/PublicationMatchedStatus.hpp>
#include <fastdds/dds/core/status/SubscriptionMatchedStatus.hpp>
#include <fastdds/dds/domain/DomainParticipant.hpp>
#include <fastdds/dds/domain/DomainParticipantFactory.hpp>
#include <fastdds/dds/domain/DomainParticipantListener.hpp>
#include <fastdds/dds/domain/qos/DomainParticipantQos.hpp>
#include <fastdds/dds/publisher/DataWriter.hpp>
#include <fastdds/dds/publisher/DataWriterListener.hpp>
#include <fastdds/dds/publisher/Publisher.hpp>
#include <fastdds/dds/subscriber/DataReader.hpp>
#include <fastdds/dds/subscriber/DataReaderListener.hpp>
#include <fastdds/dds/subscriber/SampleInfo.hpp>
#include <fastdds/dds/subscriber/Subscriber.hpp>
#include <fastdds/dds/topic/Topic.hpp>
#include <fastdds/dds/topic/TypeSupport.hpp>
#include <fastdds/rtps/common/Time_t.h>
#include <fastdds/rtps/participant/ParticipantDiscoveryInfo.h>
#include <fastdds/rtps/transport/UDPv4TransportDescriptor.h>
#include <fastdds/rtps/writer/WriterDiscoveryInfo.h>

#if defined(__linux__)
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#endif
#include <sys/resource.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

using namespace eprosima::fastdds::dds;
using eprosima::fastrtps::rtps::ParticipantDiscoveryInfo;
using eprosima::fastrtps::rtps::WriterDiscoveryInfo;

namespace
{

constexpr uint32_t DOMAIN_ID = 89;
constexpr const char* PUBLISHER_NAME = "ddspa-h9-publisher";
constexpr const char* CONSUMER_PREFIX = "ddspa-h9-consumer-";
constexpr size_t NUM_BANDS = 8;
constexpr size_t LUT_ENTRIES = 32768;
constexpr size_t PDIGEST_BYTES = 64;
constexpr size_t ROOT_BYTES = 32;
constexpr uint32_t SETTLE_MS = 2000;          // after the consumer participant is discovered
constexpr uint32_t ACK_WAIT_MS = 5000;        // reliable writers at end of window
constexpr uint32_t HEARTBEAT_MS = 100;
constexpr uint32_t BE_HISTORY_DEPTH = 64;
constexpr uint32_t REMOVAL_GRACE_MS = 1000;
constexpr uint8_t FLAG_END = 0x01;

struct StreamSpec
{
    const char* key;
    uint8_t c;              // criticality band
    uint8_t t;              // validity exponent
    uint8_t k;              // coupling
    uint8_t base_n;         // novelty of most samples
    uint8_t alt_n;          // novelty of every alt_every-th sample
    uint32_t alt_every;     // 0: never
    uint32_t rate_hz;
    uint32_t payload_bytes;
};

// Frozen H9 stream catalogue (H9_PROTOCOL.md).
const std::array<StreamSpec, 4> STREAMS = {{
    {"c0", 0, 9, 3, 7, 7, 0, 20, 0},
    {"c1", 1, 11, 2, 7, 7, 0, 20, 0},
    {"c3", 3, 12, 0, 3, 3, 0, 50, 256},
    {"c5", 5, 15, 0, 0, 3, 5, 50, 8192},
}};

// ---------------------------------------------------------------- utilities

std::mutex g_log_mutex;

void log_line(const std::string& line)
{
    std::lock_guard<std::mutex> lock(g_log_mutex);
    std::cout << line << '\n';
    std::cout.flush();
}

#ifdef H10_PLAIN
using SampleType = ddspa::H10Plain;
using SamplePubSubType = ddspa::H10PlainPubSubType;
constexpr const char* BUILD_KIND = "plain";
#else
using SampleType = ddspa::H9Sample;
using SamplePubSubType = ddspa::H9SamplePubSubType;
constexpr const char* BUILD_KIND = "ddspa";
#endif

// H10_QUIET=1 turns off the per-sample log lines (publisher: src, consumer:
// dds_receive). Summaries, events and violations are always logged.
bool g_quiet = false;

// Processor time and peak resident memory of this process so far.
void log_resource_usage(const char* role)
{
    struct rusage usage;
    getrusage(RUSAGE_SELF, &usage);
    const long long user_us = usage.ru_utime.tv_sec * 1000000ll + usage.ru_utime.tv_usec;
    const long long system_us = usage.ru_stime.tv_sec * 1000000ll + usage.ru_stime.tv_usec;
    std::ostringstream line;
    line << "{\"event\":\"resource_usage\",\"role\":\"" << role << "\",\"build\":\"" << BUILD_KIND
         << "\",\"quiet\":" << (g_quiet ? "true" : "false")
         << ",\"user_us\":" << user_us << ",\"system_us\":" << system_us
         << ",\"maxrss_kb\":" << usage.ru_maxrss
         << ",\"voluntary_switches\":" << usage.ru_nvcsw
         << ",\"involuntary_switches\":" << usage.ru_nivcsw << "}";
    log_line(line.str());
}

uint64_t steady_ns()
{
    return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
               std::chrono::steady_clock::now().time_since_epoch()).count());
}

uint64_t system_ns()
{
    return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
               std::chrono::system_clock::now().time_since_epoch()).count());
}

std::string hex(const uint8_t* data, size_t size)
{
    std::ostringstream out;
    out << std::hex << std::setfill('0');
    for (size_t i = 0; i < size; ++i)
    {
        out << std::setw(2) << static_cast<unsigned>(data[i]);
    }
    return out.str();
}

std::vector<uint8_t> unhex(const std::string& text, size_t bytes, const char* what)
{
    if (text.size() != bytes * 2)
    {
        throw std::runtime_error(std::string(what) + " has the wrong length");
    }
    std::vector<uint8_t> out(bytes);
    for (size_t i = 0; i < bytes; ++i)
    {
        out[i] = static_cast<uint8_t>(std::stoul(text.substr(2 * i, 2), nullptr, 16));
    }
    return out;
}

std::string json_string(const std::string& raw)
{
    std::string out = "\"";
    for (char c : raw)
    {
        if (c == '"' || c == '\\')
        {
            out += '\\';
            out += c;
        }
        else if (static_cast<unsigned char>(c) < 0x20)
        {
            out += '?';
        }
        else
        {
            out += c;
        }
    }
    return out + "\"";
}

const char* required_env(const char* name)
{
    const char* raw = std::getenv(name);
    if (raw == nullptr || raw[0] == '\0')
    {
        throw std::runtime_error(std::string("missing environment variable ") + name);
    }
    return raw;
}

std::string env_or(const char* name, const char* fallback)
{
    const char* raw = std::getenv(name);
    return (raw == nullptr || raw[0] == '\0') ? fallback : raw;
}

void install_clone3_enosys_workaround_if_requested()
{
    const char* requested = std::getenv("DDSPA_CLONE3_ENOSYS");
    if (requested == nullptr || std::strcmp(requested, "1") != 0)
    {
        return;
    }
#if defined(__linux__) && defined(__NR_clone3) && defined(__NR_seccomp)
    // Same four-instruction filter as the H6 and H3 endpoints: Docker 19
    // returns EPERM for clone3 on Linux 4.9; glibc falls back only on ENOSYS.
    struct sock_filter filter[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone3, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | (ENOSYS & SECCOMP_RET_DATA)),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    struct sock_fprog program = {
        static_cast<unsigned short>(sizeof(filter) / sizeof(filter[0])),
        filter,
    };
    if (::prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 ||
            ::syscall(__NR_seccomp, SECCOMP_SET_MODE_FILTER, 0, &program) != 0)
    {
        throw std::runtime_error("could not install clone3 ENOSYS compatibility filter");
    }
    log_line("{\"event\":\"clone3_compatibility_filter\",\"installed\":true}");
#else
    throw std::runtime_error("clone3 compatibility requested on an unsupported build");
#endif
}

std::string guid_string(const eprosima::fastrtps::rtps::GUID_t& guid)
{
    std::ostringstream out;
    out << guid;
    return out.str();
}

// ------------------------------------------------------------------- policy

struct Phb
{
    bool admit;
    bool reliable;
    unsigned redundancy;
    unsigned queue_band;
    bool aggregation;
    unsigned downsample;
};

Phb decode(uint16_t raw)
{
    Phb out;
    out.admit = ((raw >> 15) & 1) != 0;
    out.reliable = ((raw >> 14) & 1) != 0;
    out.redundancy = (raw >> 11) & 0x7;
    out.queue_band = (raw >> 8) & 0x7;
    out.aggregation = ((raw >> 7) & 1) != 0;
    out.downsample = (raw >> 3) & 0xf;
    return out;
}

uint16_t pack_qcd(uint8_t c, uint8_t t, uint8_t n, uint8_t k)
{
    // criticality(3) | validity(4) | novelty(3) | role(2)=0 | reserved(2)=0 | coupling(2)
    return static_cast<uint16_t>((c << 13) | (t << 9) | (n << 6) | k);
}

size_t lut_index(uint16_t qcd, uint8_t tier)
{
    const size_t c = (qcd >> 13) & 0x7;
    const size_t t = (qcd >> 9) & 0xf;
    const size_t n = (qcd >> 6) & 0x7;
    const size_t k = qcd & 0x3;
    const size_t semantic = (c << 9) | (t << 5) | (n << 2) | k;
    return semantic * 8 + (tier & 0x7);
}

struct Policy
{
    std::vector<uint16_t> table;                 // what the classifier uses
    std::array<std::string, NUM_BANDS> fp8;      // advertised band fingerprints (16 hex each)
    std::vector<uint8_t> pdigest;                // advertised 64-byte digest
    std::vector<uint8_t> root;                   // advertised whole-policy identifier
    std::string table_path;

    uint16_t lookup(uint16_t qcd, uint8_t tier) const
    {
        return table[lut_index(qcd, tier)];
    }
};

// The table and the advertised identifiers arrive as separate provisioning
// artifacts on purpose: a deployment can update one and miss the other.
Policy load_policy(bool with_table = true)
{
    Policy policy;
    policy.table_path = required_env("H9_TABLE");
    if (with_table)
    {
    std::ifstream in(policy.table_path, std::ios::binary);
    if (!in)
    {
        throw std::runtime_error("cannot open H9_TABLE " + policy.table_path);
    }
    std::vector<uint8_t> raw((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    if (raw.size() != LUT_ENTRIES * 2)
    {
        throw std::runtime_error("H9_TABLE must hold 32768 little-endian u16 words");
    }
    policy.table.resize(LUT_ENTRIES);
    for (size_t i = 0; i < LUT_ENTRIES; ++i)
    {
        policy.table[i] = static_cast<uint16_t>(raw[2 * i] | (raw[2 * i + 1] << 8));
    }
    }
    std::stringstream items(required_env("H9_FP8"));
    std::string item;
    size_t band = 0;
    while (std::getline(items, item, ','))
    {
        if (band >= NUM_BANDS || item.size() != 16)
        {
            throw std::runtime_error("H9_FP8 must hold eight 16-character fingerprints");
        }
        policy.fp8[band++] = item;
    }
    if (band != NUM_BANDS)
    {
        throw std::runtime_error("H9_FP8 must hold eight fingerprints");
    }
    policy.pdigest = unhex(required_env("H9_PDIGEST"), PDIGEST_BYTES, "H9_PDIGEST");
    policy.root = unhex(required_env("H9_ROOT"), ROOT_BYTES, "H9_ROOT");
    return policy;
}

std::string partition_name(size_t band, const std::string& fp8)
{
    return "pa1-b" + std::to_string(band) + "-" + fp8;
}

std::vector<uint8_t> user_data_of(const Policy& policy)
{
    std::vector<uint8_t> out(policy.pdigest);
    out.insert(out.end(), policy.root.begin(), policy.root.end());
    return out;
}

// ------------------------------------------------------- discovery tracking

struct PeerInfo
{
    std::string name;
    std::string guid;
    std::vector<uint8_t> user_data;
    uint64_t discovered_ns = 0;
};

struct WriterInfo
{
    std::string guid;
    std::string topic;
    bool reliable = false;
    std::vector<std::string> partitions;
};

class Discovery : public DomainParticipantListener
{
public:

    explicit Discovery(std::string role)
        : role_(std::move(role))
    {
    }

    void on_participant_discovery(DomainParticipant*, ParticipantDiscoveryInfo&& info) override
    {
        handle_participant(info);
    }

    void on_participant_discovery(DomainParticipant*, ParticipantDiscoveryInfo&& info,
            bool& should_be_ignored) override
    {
        should_be_ignored = false;
        handle_participant(info);
    }

    void on_publisher_discovery(DomainParticipant*, WriterDiscoveryInfo&& info) override
    {
        handle_writer(info);
    }

    void on_publisher_discovery(DomainParticipant*, WriterDiscoveryInfo&& info,
            bool& should_be_ignored) override
    {
        should_be_ignored = false;
        handle_writer(info);
    }

    template<typename Pred>
    bool wait_for(Pred pred, std::chrono::milliseconds timeout)
    {
        std::unique_lock<std::mutex> lock(mutex_);
        return cv_.wait_for(lock, timeout, [&] { return pred(peers_, removed_); });
    }

    std::map<std::string, PeerInfo> peers()
    {
        std::lock_guard<std::mutex> lock(mutex_);
        return peers_;
    }

    // Reliability kind the middleware discovered for a remote writer.
    bool writer_reliability(const std::string& guid, bool* reliable)
    {
        std::lock_guard<std::mutex> lock(mutex_);
        auto found = writers_.find(guid);
        if (found == writers_.end())
        {
            return false;
        }
        *reliable = found->second.reliable;
        return true;
    }

    std::function<void(const WriterInfo&)> on_writer;

private:

    void handle_participant(const ParticipantDiscoveryInfo& info)
    {
        const std::string guid = guid_string(info.info.m_guid);
        const std::string name = info.info.m_participantName.to_string();
        const auto& data = info.info.m_userData.data_vec();
        std::vector<uint8_t> user_data(data.begin(), data.end());
        const char* status = "other";
        bool discovered = false;
        bool removed = false;
        switch (info.status)
        {
            case ParticipantDiscoveryInfo::DISCOVERED_PARTICIPANT:
                status = "discovered"; discovered = true; break;
            case ParticipantDiscoveryInfo::CHANGED_QOS_PARTICIPANT:
                status = "changed_qos"; break;
            case ParticipantDiscoveryInfo::REMOVED_PARTICIPANT:
                status = "removed"; removed = true; break;
            case ParticipantDiscoveryInfo::DROPPED_PARTICIPANT:
                status = "dropped"; removed = true; break;
            default:
                break;
        }
        const uint64_t now = steady_ns();
        {
            std::lock_guard<std::mutex> lock(mutex_);
            const std::string key = guid + "/" + status;
            if (seen_.count(key) != 0)
            {
                return;  // both listener overloads may fire for one event
            }
            seen_.insert(key);
            if (discovered)
            {
                peers_[guid] = PeerInfo{name, guid, user_data, now};
            }
            if (removed)
            {
                removed_.insert(guid);
            }
        }
        std::ostringstream line;
        line << "{\"event\":\"participant_" << status << "\""
             << ",\"role\":" << json_string(role_)
             << ",\"peer_name\":" << json_string(name)
             << ",\"peer_guid\":" << json_string(guid)
             << ",\"user_data_len\":" << user_data.size()
             << ",\"steady_ns\":" << now << "}";
        log_line(line.str());
        cv_.notify_all();
    }

    void handle_writer(const WriterDiscoveryInfo& info)
    {
        if (info.status != WriterDiscoveryInfo::DISCOVERED_WRITER)
        {
            return;
        }
        WriterInfo writer;
        writer.guid = guid_string(info.info.guid());
        writer.topic = info.info.topicName().to_string();
        writer.reliable = info.info.m_qos.m_reliability.kind == RELIABLE_RELIABILITY_QOS;
        writer.partitions = info.info.m_qos.m_partition.names();
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (writers_.count(writer.guid) != 0)
            {
                return;
            }
            writers_[writer.guid] = writer;
        }
        std::ostringstream line;
        line << "{\"event\":\"writer_discovered\",\"role\":" << json_string(role_)
             << ",\"topic\":" << json_string(writer.topic)
             << ",\"writer_guid\":" << json_string(writer.guid)
             << ",\"reliability\":\"" << (writer.reliable ? "reliable" : "best_effort") << "\""
             << ",\"partitions\":[";
        for (size_t i = 0; i < writer.partitions.size(); ++i)
        {
            line << (i ? "," : "") << json_string(writer.partitions[i]);
        }
        line << "],\"steady_ns\":" << steady_ns() << "}";
        log_line(line.str());
        if (on_writer)
        {
            on_writer(writer);
        }
    }

    std::string role_;
    std::mutex mutex_;
    std::condition_variable cv_;
    std::map<std::string, PeerInfo> peers_;
    std::set<std::string> removed_;
    std::set<std::string> seen_;
    std::map<std::string, WriterInfo> writers_;
};

DomainParticipant* make_participant(
        const std::string& interface_address,
        const std::string& name,
        const std::vector<uint8_t>& user_data,
        DomainParticipantListener* listener)
{
    DomainParticipantQos qos = PARTICIPANT_QOS_DEFAULT;
    qos.name(name);
    if (!user_data.empty())
    {
        qos.user_data().data_vec(user_data);
    }
    qos.transport().use_builtin_transports = false;
    auto udp = std::make_shared<eprosima::fastdds::rtps::UDPv4TransportDescriptor>();
    udp->interfaceWhiteList.push_back(interface_address);
    qos.transport().user_transports.push_back(udp);
    StatusMask mask = StatusMask::none();
    return DomainParticipantFactory::get_instance()->create_participant(
        DOMAIN_ID, qos, listener, mask);
}

std::string topic_name(const StreamSpec& spec, bool reliable)
{
    return std::string("ddspa_h9_") + spec.key + (reliable ? "_rel" : "_be");
}

// ---------------------------------------------------------------- publisher

class WriterListener : public DataWriterListener
{
public:

    explicit WriterListener(std::string topic)
        : topic_(std::move(topic))
    {
    }

    void on_publication_matched(DataWriter*, const PublicationMatchedStatus& status) override
    {
        matched.store(status.current_count);
        std::ostringstream line;
        line << "{\"event\":\"publication_matched\",\"topic\":" << json_string(topic_)
             << ",\"current_count\":" << status.current_count
             << ",\"total_count\":" << status.total_count
             << ",\"steady_ns\":" << steady_ns() << "}";
        log_line(line.str());
    }

    std::atomic<int> matched{0};

private:

    std::string topic_;
};

std::vector<uint8_t> parse_tiers(const std::string& text)
{
    std::vector<uint8_t> out;
    std::stringstream items(text);
    std::string item;
    while (std::getline(items, item, ','))
    {
        const unsigned long value = std::stoul(item);
        if (value > 7)
        {
            throw std::runtime_error("H9_TIERS entries must be 0 to 7");
        }
        out.push_back(static_cast<uint8_t>(value));
    }
    if (out.empty())
    {
        throw std::runtime_error("H9_TIERS is empty");
    }
    return out;
}

int publisher_main(const std::string& iface, uint32_t segment_s)
{
    const std::string run_id = required_env("H9_RUN_ID");
    const std::string carrier = env_or("H9_CARRIER", "partition");
    const std::string fault = env_or("H9_FAULT", "none");
    const std::vector<uint8_t> tiers = parse_tiers(env_or("H9_TIERS", "7,5,4,2"));
    if (carrier != "partition" && carrier != "plain")
    {
        throw std::runtime_error("H9_CARRIER must be partition or plain");
    }
    static const std::set<std::string> faults = {
        "none", "drop-copies", "wrong-reliability", "skip-decimation", "silent-drop"};
    if (faults.count(fault) == 0)
    {
        throw std::runtime_error("unknown H9_FAULT " + fault);
    }
    const Policy policy = load_policy();
    const uint32_t duration_s = segment_s * static_cast<uint32_t>(tiers.size());

    Discovery discovery("publisher");
    auto* participant = make_participant(iface, PUBLISHER_NAME,
            carrier == "plain" ? user_data_of(policy) : std::vector<uint8_t>(), &discovery);
    if (participant == nullptr)
    {
        std::cerr << "participant creation failed" << std::endl;
        return 2;
    }
    TypeSupport type(new SamplePubSubType());
    type.register_type(participant);

    // One Publisher per band so that each band can carry its own partition.
    std::map<uint8_t, Publisher*> publishers;
    auto publisher_for = [&](uint8_t band) {
        const uint8_t key = carrier == "partition" ? band : 0xff;
        auto found = publishers.find(key);
        if (found != publishers.end())
        {
            return found->second;
        }
        PublisherQos qos = PUBLISHER_QOS_DEFAULT;
        if (carrier == "partition")
        {
            qos.partition().push_back(partition_name(band, policy.fp8[band]).c_str());
        }
        auto* created = participant->create_publisher(qos, nullptr);
        if (created == nullptr)
        {
            throw std::runtime_error("publisher creation failed");
        }
        publishers[key] = created;
        return created;
    };

    std::vector<std::unique_ptr<WriterListener>> listeners;
    std::vector<std::array<DataWriter*, 2>> writers(STREAMS.size());   // [0] best effort, [1] reliable
    for (size_t s = 0; s < STREAMS.size(); ++s)
    {
        const auto& spec = STREAMS[s];
        for (int reliable = 0; reliable < 2; ++reliable)
        {
            const std::string name = topic_name(spec, reliable != 0);
            auto* topic = participant->create_topic(name, type.get_type_name(), TOPIC_QOS_DEFAULT);
            listeners.emplace_back(new WriterListener(name));
            DataWriterQos qos = DATAWRITER_QOS_DEFAULT;
            qos.durability().kind = VOLATILE_DURABILITY_QOS;
            if (reliable)
            {
                qos.reliability().kind = RELIABLE_RELIABILITY_QOS;
                qos.history().kind = KEEP_ALL_HISTORY_QOS;
                qos.reliable_writer_qos().times.heartbeatPeriod =
                        eprosima::fastrtps::Duration_t(0, HEARTBEAT_MS * 1000000u);
            }
            else
            {
                qos.reliability().kind = BEST_EFFORT_RELIABILITY_QOS;
                qos.history().kind = KEEP_LAST_HISTORY_QOS;
                qos.history().depth = BE_HISTORY_DEPTH;
            }
            auto* writer = publisher_for(spec.c)->create_datawriter(topic, qos, listeners.back().get());
            if (writer == nullptr)
            {
                std::cerr << "writer creation failed for " << name << std::endl;
                return 3;
            }
            writers[s][reliable] = writer;
        }
    }

    {
        std::ostringstream line;
        line << "{\"event\":\"publisher_config\",\"run_id\":" << json_string(run_id)
             << ",\"domain\":" << DOMAIN_ID << ",\"carrier\":" << json_string(carrier)
             << ",\"fault\":" << json_string(fault)
             << ",\"table\":" << json_string(policy.table_path)
             << ",\"segment_s\":" << segment_s << ",\"duration_s\":" << duration_s
             << ",\"tiers\":[";
        for (size_t i = 0; i < tiers.size(); ++i)
        {
            line << (i ? "," : "") << static_cast<unsigned>(tiers[i]);
        }
        line << "],\"fp8\":[";
        for (size_t b = 0; b < NUM_BANDS; ++b)
        {
            line << (b ? "," : "") << json_string(policy.fp8[b]);
        }
        line << "],\"root\":\"" << hex(policy.root.data(), policy.root.size()) << "\""
             << ",\"settle_ms\":" << SETTLE_MS << ",\"steady_ns\":" << steady_ns()
             << ",\"system_ns\":" << system_ns() << "}";
        log_line(line.str());
    }

    const bool found = discovery.wait_for(
        [](const std::map<std::string, PeerInfo>& peers, const std::set<std::string>&) {
            for (const auto& item : peers)
            {
                if (item.second.name.rfind(CONSUMER_PREFIX, 0) == 0)
                {
                    return true;
                }
            }
            return false;
        }, std::chrono::milliseconds(30000));
    if (!found)
    {
        log_line("{\"event\":\"publisher_abort\",\"reason\":\"consumer not discovered in 30 s\"}");
        participant->delete_contained_entities();
        DomainParticipantFactory::get_instance()->delete_participant(participant);
        return 4;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(SETTLE_MS));
    {
        std::ostringstream line;
        line << "{\"event\":\"match_state\"";
        for (size_t i = 0; i < listeners.size(); ++i)
        {
            const auto& spec = STREAMS[i / 2];
            line << ",\"" << spec.key << (i % 2 ? "_rel" : "_be") << "\":" << listeners[i]->matched.load();
        }
        line << ",\"steady_ns\":" << steady_ns() << "}";
        log_line(line.str());
    }

    const auto start = std::chrono::steady_clock::now() + std::chrono::milliseconds(100);
    {
        std::ostringstream line;
        line << "{\"event\":\"publish_start\",\"steady_ns\":"
             << std::chrono::duration_cast<std::chrono::nanoseconds>(
                    start.time_since_epoch()).count()
             << ",\"system_ns\":" << system_ns() << "}";
        log_line(line.str());
    }

    std::vector<std::thread> threads;
    std::vector<uint32_t> carried(STREAMS.size(), 0);
    std::vector<uint32_t> copies_written(STREAMS.size(), 0);
    std::vector<uint32_t> write_failures(STREAMS.size(), 0);
    for (size_t s = 0; s < STREAMS.size(); ++s)
    {
        threads.emplace_back([&, s]() {
            const auto& spec = STREAMS[s];
            const uint32_t count = duration_s * spec.rate_hz;
            const uint32_t per_segment = segment_s * spec.rate_hz;
            const uint64_t period_ns = 1000000000ull / spec.rate_hz;
            SampleType sample;
            sample.run_id(run_id);
            sample.stream(static_cast<uint8_t>(s));
            uint32_t withheld = 0;
            uint32_t carried_index = 0;
            for (uint32_t seq = 0; seq < count; ++seq)
            {
                std::this_thread::sleep_until(start + std::chrono::nanoseconds(seq * period_ns));
                const uint8_t tier = tiers[std::min<size_t>(seq / per_segment, tiers.size() - 1)];
                const uint8_t novelty = (spec.alt_every != 0 && seq % spec.alt_every == 0)
                        ? spec.alt_n : spec.base_n;
                const uint16_t qcd = pack_qcd(spec.c, spec.t, novelty, spec.k);
                const uint16_t phb = policy.lookup(qcd, tier);   // the reported codeword
                const Phb treatment = decode(phb);

                const char* action = "sent";
                unsigned copies = 0;
                bool use_reliable = treatment.reliable;
                bool ok = true;
                const uint32_t declared = withheld;
                if (!treatment.admit)
                {
                    action = "shed";
                    ++withheld;
                }
                else if (fault != "skip-decimation" &&
                        (seq & ((1u << treatment.downsample) - 1u)) != 0)
                {
                    action = "decimated";
                    ++withheld;
                }
                else if (fault == "silent-drop" && carried_index++ % 10 == 9)
                {
                    // Lost below the shim: not sent, and not declared as withheld.
                    action = "fault_dropped";
                    withheld = 0;
                }
                else
                {
                    if (fault != "silent-drop")
                    {
                        ++carried_index;
                    }
                    copies = fault == "drop-copies" ? 1u : 1u + treatment.redundancy;
                    if (fault == "wrong-reliability" && treatment.reliable)
                    {
                        use_reliable = false;
                    }
#ifndef H10_PLAIN
                    sample.seq(seq);
                    sample.withheld(declared);
                    sample.qcd(qcd);
                    sample.phb(phb);
                    sample.tier(tier);
                    sample.flags(0);
#endif
                    sample.payload(std::vector<uint8_t>(spec.payload_bytes,
                            static_cast<uint8_t>(seq & 0xff)));
                    for (unsigned copy = 0; copy < copies; ++copy)
                    {
#ifndef H10_PLAIN
                        sample.copy(static_cast<uint8_t>(copy));
#endif
                        sample.sent_steady_ns(steady_ns());
                        if (writers[s][use_reliable ? 1 : 0]->write(&sample))
                        {
                            ++copies_written[s];
                        }
                        else
                        {
                            ok = false;
                            ++write_failures[s];
                        }
                    }
                    ++carried[s];
                    withheld = 0;
                }
                if (g_quiet)
                {
                    continue;
                }
                std::ostringstream line;
                line << "{\"event\":\"src\",\"stream\":\"" << spec.key << "\",\"seq\":" << seq
                     << ",\"tier\":" << static_cast<unsigned>(tier) << ",\"qcd\":" << qcd
                     << ",\"phb\":" << phb << ",\"action\":\"" << action << "\""
                     << ",\"copies\":" << copies
                     << ",\"channel\":\"" << (use_reliable ? "rel" : "be") << "\""
                     << ",\"withheld\":" << declared
                     << ",\"write_ok\":" << (ok ? "true" : "false")
                     << ",\"steady_ns\":" << steady_ns() << "}";
                log_line(line.str());
            }
#ifndef H10_PLAIN
            // End-of-stream record: closes the last run of withheld samples.
            sample.seq(count);
            sample.withheld(withheld);
            sample.qcd(0);
            sample.phb(0);
            sample.tier(0);
            sample.copy(0);
            sample.flags(FLAG_END);
            sample.payload(std::vector<uint8_t>());
            sample.sent_steady_ns(steady_ns());
            const bool ok = writers[s][1]->write(&sample);
            std::ostringstream line;
            line << "{\"event\":\"end_record\",\"stream\":\"" << spec.key << "\",\"seq\":" << count
                 << ",\"withheld\":" << withheld << ",\"write_ok\":" << (ok ? "true" : "false")
                 << ",\"steady_ns\":" << steady_ns() << "}";
            log_line(line.str());
#else
            (void)withheld;
#endif
        });
    }
    for (auto& thread : threads)
    {
        thread.join();
    }
    log_line("{\"event\":\"publish_end\",\"steady_ns\":" + std::to_string(steady_ns()) + "}");

    for (size_t s = 0; s < STREAMS.size(); ++s)
    {
        const eprosima::fastrtps::Duration_t timeout(
            static_cast<int32_t>(ACK_WAIT_MS / 1000),
            static_cast<uint32_t>((ACK_WAIT_MS % 1000) * 1000000));
        const bool acknowledged =
                writers[s][1]->wait_for_acknowledgments(timeout) == ReturnCode_t::RETCODE_OK;
        std::ostringstream line;
        line << "{\"event\":\"publisher_ack_wait\",\"stream\":\"" << STREAMS[s].key << "\""
             << ",\"acknowledged\":" << (acknowledged ? "true" : "false")
             << ",\"steady_ns\":" << steady_ns() << "}";
        log_line(line.str());
    }
    {
        std::ostringstream line;
        line << "{\"event\":\"publisher_summary\"";
        for (size_t s = 0; s < STREAMS.size(); ++s)
        {
            line << ",\"" << STREAMS[s].key << "\":{\"carried\":" << carried[s]
                 << ",\"copies_written\":" << copies_written[s]
                 << ",\"write_failures\":" << write_failures[s] << "}";
        }
        line << "}";
        log_line(line.str());
    }
    participant->delete_contained_entities();
    DomainParticipantFactory::get_instance()->delete_participant(participant);
    log_resource_usage("publisher");
    return 0;
}

// ----------------------------------------------------------------- consumer

struct Record
{
    uint16_t qcd = 0;
    uint16_t phb = 0;
    uint8_t tier = 0;
    uint32_t withheld = 0;
    uint32_t copies = 0;
    uint64_t first_ns = 0;
};

struct StreamState
{
    std::mutex mutex;
    std::map<uint32_t, Record> records;
    bool have_end = false;
    uint32_t end_seq = 0;
    uint32_t end_withheld = 0;
    uint32_t copies_received = 0;
    uint64_t payload_bytes = 0;
    uint32_t audit_fail_seqs = 0;
    uint32_t reliability_flags = 0;
    uint32_t decimation_flags = 0;
    uint32_t admission_flags = 0;
    uint32_t descriptor_flags = 0;
    uint32_t omission_flags = 0;
    uint32_t omitted_samples = 0;
    uint32_t redundancy_flags = 0;
    bool readers_created = false;
    bool refused = false;
};

struct ConsumerContext
{
    const Policy* policy = nullptr;
    Discovery* discovery = nullptr;
    std::array<StreamState, 4> streams;
};

class ReaderListener : public DataReaderListener
{
public:

    ReaderListener(size_t stream, bool reliable, ConsumerContext* context)
        : stream_(stream)
        , reliable_(reliable)
        , context_(context)
    {
    }

    void on_subscription_matched(DataReader*, const SubscriptionMatchedStatus& status) override
    {
        std::ostringstream line;
        line << "{\"event\":\"subscription_matched\",\"stream\":\"" << STREAMS[stream_].key
             << "\",\"channel\":\"" << (reliable_ ? "rel" : "be") << "\""
             << ",\"current_count\":" << status.current_count
             << ",\"total_count\":" << status.total_count
             << ",\"steady_ns\":" << steady_ns() << "}";
        log_line(line.str());
    }

    void on_data_available(DataReader* reader) override
    {
        SampleType sample;
        SampleInfo info;
        while (reader->take_next_sample(&sample, &info) == ReturnCode_t::RETCODE_OK)
        {
            if (!info.valid_data)
            {
                continue;
            }
            handle(sample, info);
        }
    }

private:

    void violation(const char* kind, uint32_t seq, uint64_t now, const std::string& extra)
    {
        std::ostringstream line;
        line << "{\"event\":\"treatment_violation\",\"kind\":\"" << kind << "\",\"stream\":\""
             << STREAMS[stream_].key << "\",\"seq\":" << seq << extra
             << ",\"operator_visible\":true,\"steady_ns\":" << now << "}";
        log_line(line.str());
    }

    void handle(const SampleType& sample, const SampleInfo& info)
    {
#ifdef H10_PLAIN
        // Baseline: count the copy and do nothing else.
        (void)info;
        auto& plain_state = context_->streams[stream_];
        std::lock_guard<std::mutex> plain_lock(plain_state.mutex);
        ++plain_state.copies_received;
        plain_state.payload_bytes += sample.payload().size();
#else
        const uint64_t now = steady_ns();
        const auto& spec = STREAMS[stream_];
        auto& state = context_->streams[stream_];
        const uint32_t seq = sample.seq();

        // What the middleware itself reports about the writer of this sample.
        const std::string writer_guid = guid_string(info.sample_identity.writer_guid());
        bool observed_reliable = reliable_;
        const bool from_discovery =
                context_->discovery->writer_reliability(writer_guid, &observed_reliable);

        std::lock_guard<std::mutex> lock(state.mutex);
        if (sample.flags() & FLAG_END)
        {
            state.have_end = true;
            state.end_seq = seq;
            state.end_withheld = sample.withheld();
            std::ostringstream line;
            line << "{\"event\":\"end_record_received\",\"stream\":\"" << spec.key
                 << "\",\"seq\":" << seq << ",\"withheld\":" << sample.withheld()
                 << ",\"run_id\":" << json_string(sample.run_id().to_string())
                 << ",\"steady_ns\":" << now << "}";
            log_line(line.str());
            return;
        }

        ++state.copies_received;
        state.payload_bytes += sample.payload().size();
        const uint16_t qcd = sample.qcd();
        const uint16_t reported = sample.phb();
        const uint8_t tier = sample.tier();
        const uint16_t expected = context_->policy->lookup(qcd, tier);
        if (!g_quiet)
        {
            std::ostringstream line;
            line << "{\"event\":\"dds_receive\",\"stream\":\"" << spec.key << "\",\"seq\":" << seq
                 << ",\"copy\":" << static_cast<unsigned>(sample.copy())
                 << ",\"tier\":" << static_cast<unsigned>(tier) << ",\"qcd\":" << qcd
                 << ",\"phb\":" << reported << ",\"expected\":" << expected
                 << ",\"withheld\":" << sample.withheld()
                 << ",\"channel\":\"" << (reliable_ ? "rel" : "be") << "\""
                 << ",\"writer_reliable\":" << (observed_reliable ? "true" : "false")
                 << ",\"reliability_source\":\"" << (from_discovery ? "discovery" : "reader") << "\""
                 << ",\"payload_bytes\":" << sample.payload().size()
                 << ",\"received_steady_ns\":" << now
                 << ",\"sent_steady_ns\":" << sample.sent_steady_ns()
                 << ",\"run_id\":" << json_string(sample.run_id().to_string()) << "}";
            log_line(line.str());
        }

        auto found = state.records.find(seq);
        if (found != state.records.end())
        {
            ++found->second.copies;
            return;   // the checks below run once per carried source sample
        }
        Record record;
        record.qcd = qcd;
        record.phb = reported;
        record.tier = tier;
        record.withheld = sample.withheld();
        record.copies = 1;
        record.first_ns = now;
        state.records[seq] = record;

        if (((qcd >> 13) & 0x7) != spec.c)
        {
            ++state.descriptor_flags;
            violation("descriptor", seq, now, ",\"qcd\":" + std::to_string(qcd));
        }

        // Report check: one lookup in the local table and one comparison.
        if (expected != reported)
        {
            ++state.audit_fail_seqs;
            std::ostringstream line;
            line << "{\"event\":\"audit_fail\",\"stream\":\"" << spec.key << "\",\"seq\":" << seq
                 << ",\"qcd\":" << qcd << ",\"tier\":" << static_cast<unsigned>(tier)
                 << ",\"expected\":" << expected << ",\"reported\":" << reported
                 << ",\"operator_visible\":true,\"steady_ns\":" << now << "}";
            log_line(line.str());
        }

        // Treatment check, per-sample part: compare what the receiver observes
        // with what the report says was done.
        const Phb claim = decode(reported);
        if (!claim.admit)
        {
            ++state.admission_flags;
            violation("admission", seq, now, ",\"reported\":" + std::to_string(reported));
        }
        else
        {
            if (observed_reliable != claim.reliable)
            {
                ++state.reliability_flags;
                violation("reliability", seq, now,
                        std::string(",\"reported_reliable\":") + (claim.reliable ? "true" : "false")
                        + ",\"writer_reliable\":" + (observed_reliable ? "true" : "false"));
            }
            if ((seq & ((1u << claim.downsample) - 1u)) != 0)
            {
                ++state.decimation_flags;
                violation("decimation", seq, now,
                        ",\"reported_exponent\":" + std::to_string(claim.downsample));
            }
        }
#endif
    }

    size_t stream_;
    bool reliable_;
    ConsumerContext* context_;
};

#ifndef H10_PLAIN
// Treatment check, per-stream part: run once the stream has ended. Every gap
// in the source sequence must have been declared by the writer, and every
// carried sample must have arrived in the reported number of copies.
void end_of_stream_checks(ConsumerContext& context)
{
    for (size_t s = 0; s < STREAMS.size(); ++s)
    {
        auto& state = context.streams[s];
        std::lock_guard<std::mutex> lock(state.mutex);
        if (!state.readers_created)
        {
            continue;
        }
        const uint64_t now = steady_ns();
        int64_t previous = -1;
        auto omission = [&](uint32_t at, int64_t gap, uint32_t declared, const char* where) {
            ++state.omission_flags;
            state.omitted_samples += static_cast<uint32_t>(gap > declared ? gap - declared : 0);
            std::ostringstream line;
            line << "{\"event\":\"treatment_violation\",\"kind\":\"omission\",\"stream\":\""
                 << STREAMS[s].key << "\",\"seq\":" << at << ",\"gap\":" << gap
                 << ",\"declared_withheld\":" << declared << ",\"at\":\"" << where << "\""
                 << ",\"operator_visible\":true,\"steady_ns\":" << now << "}";
            log_line(line.str());
        };
        for (const auto& item : state.records)
        {
            const int64_t gap = static_cast<int64_t>(item.first) - previous - 1;
            if (gap != static_cast<int64_t>(item.second.withheld))
            {
                omission(item.first, gap, item.second.withheld, "sample");
            }
            const Phb claim = decode(item.second.phb);
            if (claim.admit && item.second.copies != 1u + claim.redundancy)
            {
                ++state.redundancy_flags;
                std::ostringstream line;
                line << "{\"event\":\"treatment_violation\",\"kind\":\"redundancy\",\"stream\":\""
                     << STREAMS[s].key << "\",\"seq\":" << item.first
                     << ",\"copies\":" << item.second.copies
                     << ",\"reported_copies\":" << (1u + claim.redundancy)
                     << ",\"operator_visible\":true,\"steady_ns\":" << now << "}";
                log_line(line.str());
            }
            previous = item.first;
        }
        if (state.have_end)
        {
            const int64_t gap = static_cast<int64_t>(state.end_seq) - previous - 1;
            if (gap != static_cast<int64_t>(state.end_withheld))
            {
                omission(state.end_seq, gap, state.end_withheld, "end");
            }
        }
        else
        {
            log_line(std::string("{\"event\":\"end_record_missing\",\"stream\":\"")
                    + STREAMS[s].key + "\",\"steady_ns\":" + std::to_string(now) + "}");
        }
    }
}
#endif

int consumer_main(const std::string& iface, const std::string& consumer, uint32_t cap_s)
{
    const std::string mode = required_env("H9_MATCH");
    if (mode != "partition" && mode != "userdata" && mode != "root" && mode != "none")
    {
        throw std::runtime_error("H9_MATCH must be partition, userdata, root or none");
    }
#ifdef H10_PLAIN
    const Policy policy = load_policy(false);   // identifiers only, no table
#else
    const Policy policy = load_policy();
#endif
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(cap_s);

    ConsumerContext context;
    Discovery discovery("consumer");
    context.policy = &policy;
    context.discovery = &discovery;

    // With the partition carrier the middleware refuses a band silently, so
    // the consumer reads the peer's partition from endpoint discovery and
    // raises the operator-visible event itself.
    std::mutex refusal_mutex;
    std::set<uint8_t> refused_bands;
    if (mode == "partition")
    {
        discovery.on_writer = [&](const WriterInfo& writer) {
            for (size_t s = 0; s < STREAMS.size(); ++s)
            {
                const auto& spec = STREAMS[s];
                if (writer.topic != topic_name(spec, true) && writer.topic != topic_name(spec, false))
                {
                    continue;
                }
                const std::string local = partition_name(spec.c, policy.fp8[spec.c]);
                if (std::find(writer.partitions.begin(), writer.partitions.end(), local)
                        != writer.partitions.end())
                {
                    continue;
                }
                {
                    std::lock_guard<std::mutex> lock(refusal_mutex);
                    if (!refused_bands.insert(spec.c).second)
                    {
                        continue;
                    }
                }
                {
                    std::lock_guard<std::mutex> lock(context.streams[s].mutex);
                    context.streams[s].refused = true;
                }
                std::ostringstream line;
                line << "{\"event\":\"band_refused\",\"carrier\":\"partition\",\"band\":"
                     << static_cast<unsigned>(spec.c)
                     << ",\"local\":" << json_string(local) << ",\"peer\":"
                     << json_string(writer.partitions.empty() ? "" : writer.partitions[0])
                     << ",\"operator_visible\":true,\"steady_ns\":" << steady_ns() << "}";
                log_line(line.str());
            }
        };
    }

    auto* participant = make_participant(iface, CONSUMER_PREFIX + consumer,
            (mode == "userdata" || mode == "root") ? user_data_of(policy) : std::vector<uint8_t>(),
            &discovery);
    if (participant == nullptr)
    {
        std::cerr << "participant creation failed" << std::endl;
        return 2;
    }
    TypeSupport type(new SamplePubSubType());
    type.register_type(participant);
    {
        std::ostringstream line;
        line << "{\"event\":\"consumer_config\",\"mode\":" << json_string(mode)
             << ",\"consumer\":" << json_string(consumer) << ",\"domain\":" << DOMAIN_ID
             << ",\"table\":" << json_string(policy.table_path) << ",\"fp8\":[";
        for (size_t b = 0; b < NUM_BANDS; ++b)
        {
            line << (b ? "," : "") << json_string(policy.fp8[b]);
        }
        line << "],\"root\":\"" << hex(policy.root.data(), policy.root.size()) << "\""
             << ",\"cap_s\":" << cap_s << ",\"steady_ns\":" << steady_ns()
             << ",\"system_ns\":" << system_ns() << "}";
        log_line(line.str());
    }

    std::map<uint8_t, Subscriber*> subscribers;
    auto subscriber_for = [&](uint8_t band) {
        const uint8_t key = mode == "partition" ? band : 0xff;
        auto found = subscribers.find(key);
        if (found != subscribers.end())
        {
            return found->second;
        }
        SubscriberQos qos = SUBSCRIBER_QOS_DEFAULT;
        if (mode == "partition")
        {
            qos.partition().push_back(partition_name(band, policy.fp8[band]).c_str());
        }
        auto* created = participant->create_subscriber(qos, nullptr);
        if (created == nullptr)
        {
            throw std::runtime_error("subscriber creation failed");
        }
        subscribers[key] = created;
        return created;
    };

    std::vector<std::unique_ptr<ReaderListener>> listeners;
    auto make_readers = [&](size_t s) {
        const auto& spec = STREAMS[s];
        for (int reliable = 0; reliable < 2; ++reliable)
        {
            const std::string name = topic_name(spec, reliable != 0);
            auto* topic = participant->create_topic(name, type.get_type_name(), TOPIC_QOS_DEFAULT);
            listeners.emplace_back(new ReaderListener(s, reliable != 0, &context));
            DataReaderQos qos = DATAREADER_QOS_DEFAULT;
            qos.durability().kind = VOLATILE_DURABILITY_QOS;
            if (reliable)
            {
                qos.reliability().kind = RELIABLE_RELIABILITY_QOS;
                qos.history().kind = KEEP_ALL_HISTORY_QOS;
            }
            else
            {
                qos.reliability().kind = BEST_EFFORT_RELIABILITY_QOS;
                qos.history().kind = KEEP_LAST_HISTORY_QOS;
                qos.history().depth = BE_HISTORY_DEPTH;
            }
            if (subscriber_for(spec.c)->create_datareader(topic, qos, listeners.back().get()) == nullptr)
            {
                throw std::runtime_error("reader creation failed for " + name);
            }
        }
        {
            std::lock_guard<std::mutex> lock(context.streams[s].mutex);
            context.streams[s].readers_created = true;
        }
        std::ostringstream line;
        line << "{\"event\":\"readers_created\",\"stream\":\"" << spec.key << "\",\"band\":"
             << static_cast<unsigned>(spec.c) << ",\"steady_ns\":" << steady_ns() << "}";
        log_line(line.str());
    };

    if (mode == "partition" || mode == "none")
    {
        // The middleware decides matching, so the readers exist before discovery.
        for (size_t s = 0; s < STREAMS.size(); ++s)
        {
            make_readers(s);
        }
    }

    std::string publisher_guid;
    const bool found = discovery.wait_for(
        [&](const std::map<std::string, PeerInfo>& peers, const std::set<std::string>&) {
            for (const auto& item : peers)
            {
                if (item.second.name == PUBLISHER_NAME)
                {
                    publisher_guid = item.first;
                    return true;
                }
            }
            return false;
        }, std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - std::chrono::steady_clock::now()));
    if (!found)
    {
        log_line("{\"event\":\"consumer_abort\",\"reason\":\"publisher not discovered\"}");
        participant->delete_contained_entities();
        DomainParticipantFactory::get_instance()->delete_participant(participant);
        return 4;
    }

    if (mode == "userdata" || mode == "root")
    {
        const auto peer = discovery.peers().at(publisher_guid).user_data;
        const bool well_formed = peer.size() == PDIGEST_BYTES + ROOT_BYTES;
        std::array<bool, NUM_BANDS> agreed{};
        if (mode == "root")
        {
            const bool equal = well_formed &&
                    std::memcmp(peer.data() + PDIGEST_BYTES, policy.root.data(), ROOT_BYTES) == 0;
            agreed.fill(equal);
            std::ostringstream line;
            line << "{\"event\":\"policy_agreement\",\"carrier\":\"root\",\"root_equal\":"
                 << (equal ? "true" : "false")
                 << ",\"local_root\":\"" << hex(policy.root.data(), ROOT_BYTES) << "\""
                 << ",\"peer_root\":\""
                 << (well_formed ? hex(peer.data() + PDIGEST_BYTES, ROOT_BYTES) : "") << "\""
                 << ",\"steady_ns\":" << steady_ns() << "}";
            log_line(line.str());
        }
        else
        {
            const bool root_equal = well_formed &&
                    std::memcmp(peer.data(), policy.pdigest.data(), 32) == 0;
            for (size_t b = 0; b < NUM_BANDS; ++b)
            {
                agreed[b] = root_equal || (well_formed && std::memcmp(
                            peer.data() + 32 + 4 * b, policy.pdigest.data() + 32 + 4 * b, 4) == 0);
            }
            std::ostringstream line;
            line << "{\"event\":\"policy_agreement\",\"carrier\":\"userdata\",\"root_equal\":"
                 << (root_equal ? "true" : "false") << ",\"agreed_bands\":[";
            bool first = true;
            for (size_t b = 0; b < NUM_BANDS; ++b)
            {
                if (agreed[b])
                {
                    line << (first ? "" : ",") << b;
                    first = false;
                }
            }
            line << "],\"steady_ns\":" << steady_ns() << "}";
            log_line(line.str());
        }
        for (size_t s = 0; s < STREAMS.size(); ++s)
        {
            const uint8_t band = STREAMS[s].c;
            if (agreed[band])
            {
                make_readers(s);
                continue;
            }
            {
                std::lock_guard<std::mutex> lock(context.streams[s].mutex);
                context.streams[s].refused = true;
            }
            std::ostringstream line;
            line << "{\"event\":\"band_refused\",\"carrier\":" << json_string(mode)
                 << ",\"band\":" << static_cast<unsigned>(band)
                 << ",\"operator_visible\":true,\"steady_ns\":" << steady_ns() << "}";
            log_line(line.str());
        }
    }

    const bool removed = discovery.wait_for(
        [&](const std::map<std::string, PeerInfo>&, const std::set<std::string>& gone) {
            return gone.count(publisher_guid) != 0;
        }, std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - std::chrono::steady_clock::now()));
    if (removed)
    {
        std::this_thread::sleep_for(std::chrono::milliseconds(REMOVAL_GRACE_MS));
    }

#ifndef H10_PLAIN
    end_of_stream_checks(context);
#endif

    std::ostringstream summary;
    summary << "{\"event\":\"consumer_summary\",\"mode\":" << json_string(mode)
            << ",\"consumer\":" << json_string(consumer)
            << ",\"publisher_removed\":" << (removed ? "true" : "false");
    for (size_t s = 0; s < STREAMS.size(); ++s)
    {
        auto& state = context.streams[s];
        std::lock_guard<std::mutex> lock(state.mutex);
        summary << ",\"" << STREAMS[s].key << "\":{\"readers_created\":"
                << (state.readers_created ? "true" : "false")
                << ",\"refused\":" << (state.refused ? "true" : "false")
                << ",\"copies_received\":" << state.copies_received
                << ",\"payload_bytes\":" << state.payload_bytes
                << ",\"carried_seqs\":" << state.records.size()
                << ",\"end_record\":" << (state.have_end ? "true" : "false")
                << ",\"audit_fail\":" << state.audit_fail_seqs
                << ",\"reliability\":" << state.reliability_flags
                << ",\"decimation\":" << state.decimation_flags
                << ",\"admission\":" << state.admission_flags
                << ",\"descriptor\":" << state.descriptor_flags
                << ",\"omission\":" << state.omission_flags
                << ",\"omitted_samples\":" << state.omitted_samples
                << ",\"redundancy\":" << state.redundancy_flags << "}";
    }
    summary << ",\"steady_ns\":" << steady_ns() << "}";
    log_line(summary.str());
    participant->delete_contained_entities();
    DomainParticipantFactory::get_instance()->delete_participant(participant);
    log_resource_usage("consumer");
    return 0;
}

} // namespace

int main(int argc, char** argv)
{
    try
    {
        install_clone3_enosys_workaround_if_requested();
        g_quiet = env_or("H10_QUIET", "0") == "1";
        const std::string role = argc > 1 ? argv[1] : "";
        if (role == "publisher" && argc == 4)
        {
            return publisher_main(argv[2], static_cast<uint32_t>(std::stoul(argv[3])));
        }
        if (role == "consumer" && argc == 5)
        {
            return consumer_main(argv[2], argv[3], static_cast<uint32_t>(std::stoul(argv[4])));
        }
        std::cerr << "usage: h9_dds_endpoint publisher IFACE SEGMENT_S\n"
                  << "       h9_dds_endpoint consumer IFACE NAME CAP_S\n"
                  << "env: H9_TABLE, H9_FP8, H9_PDIGEST, H9_ROOT (both roles);\n"
                  << "     H9_RUN_ID, H9_CARRIER, H9_FAULT, H9_TIERS (publisher);\n"
                  << "     H9_MATCH (consumer)" << std::endl;
        return 1;
    }
    catch (const std::exception& error)
    {
        std::cerr << error.what() << std::endl;
        return 10;
    }
}
