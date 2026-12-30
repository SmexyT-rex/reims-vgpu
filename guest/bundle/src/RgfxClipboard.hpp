// The clipboard HID's unnumbered feature report. All integers are little endian,
// as on both guest architectures. The first chunk of a copy replaces an older one.
#pragma once

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <vector>

namespace rgfxClipboard {
constexpr uint32_t limit = 1024 * 1024;
struct Report {
	char magic[4] = {'R', 'C', 'B', '1'};
	uint32_t serial = 0;
	uint32_t offset = 0;
	uint32_t total = 0;
	uint8_t bytes[1008] = {};
};
static_assert(sizeof(Report) == 1024);

template <typename Write>
bool send(const uint8_t *bytes, size_t length, uint32_t serial, Write write)
{
	if (!length || length > limit || serial == 0 || memchr(bytes, 0, length))
		return false;
	for (size_t offset = 0; offset < length; offset += sizeof(Report::bytes)) {
		Report part;
		part.serial = serial;
		part.offset = static_cast<uint32_t>(offset);
		part.total = static_cast<uint32_t>(length);
		memcpy(part.bytes, bytes + offset, std::min(length - offset, sizeof(part.bytes)));
		if (!write(part))
			return false;
	}
	return true;
}

// An empty result means idle, a lost fragment, or a malformed copy. Never
// publish a partial string or allocate from an unchecked total.
template <typename Read> std::vector<uint8_t> receive(Read read)
{
	std::vector<uint8_t> data;
	uint32_t serial = 0;
	uint32_t total = 0;
	do {
		Report part;
		if (!read(part) || memcmp(part.magic, "RCB1", 4) || !part.serial ||
		    !part.total || part.total > limit || part.offset != data.size())
			return {};
		if (data.empty()) {
			serial = part.serial;
			total = part.total;
			data.reserve(total);
		}
		if (part.serial != serial || part.total != total)
			return {};
		size_t n = std::min(total - data.size(), sizeof(part.bytes));
		if (memchr(part.bytes, 0, n))
			return {};
		data.insert(data.end(), part.bytes, part.bytes + n);
	} while (data.size() < total);
	return data;
}
} // namespace rgfxClipboard

void rgfxStartClipboard();
