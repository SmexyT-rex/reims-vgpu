#include "RgfxClipboard.hpp"

#include <cassert>
#include <string>

int main()
{
	using namespace rgfxClipboard;
	// Split a UTF-8 character at the report boundary and preserve the final newline.
	const auto text = std::string(1007, 'a') + "🌍\nשלום\n";
	std::vector<Report> parts;
	auto save = [&](const Report &part) {
		parts.push_back(part);
		return true;
	};
	const auto *bytes = reinterpret_cast<const uint8_t *>(text.data());
	assert(send(bytes, text.size(), 7, save));
	assert(parts.size() == 2 && parts[1].offset == 1008);
	assert(!send(bytes, limit + 1, 7, save));
	assert(!send(bytes, 0, 7, save));
	auto take = [&]() {
		size_t i = 0;
		return receive([&](Report &part) {
			if (i >= parts.size())
				return false;
			part = parts[i++];
			return true;
		});
	};
	auto result = take();
	assert(std::string(result.begin(), result.end()) == text);
	parts[1].serial++;
	assert(take().empty());
	parts[1].serial--;
	parts[1].offset--;
	assert(take().empty());
	parts.pop_back();
	assert(take().empty());
	parts[0].total = limit + 1;
	assert(take().empty());
}
