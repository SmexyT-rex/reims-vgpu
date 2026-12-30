// One adapter in the desktop session, when Finder creates its Reims device.
// No login item. The HID and its reports are independent of the graphics rings.
// Only the pasteboard calls run on the main queue. A slow USB transfer holds
// neither the application's event loop nor a Metal thread.
#import <AppKit/NSPasteboard.h>
#import <Foundation/Foundation.h>
#include <IOKit/hid/IOHIDKeys.h>
#include <IOKit/hid/IOHIDManager.h>
#include <cstdlib>
#include <sys/stat.h>
#include <unistd.h>

#include "RgfxClipboard.hpp"

namespace {
using namespace rgfxClipboard;

struct Session {
	dispatch_source_t timer;
	IOHIDDeviceRef device = nullptr;
	NSInteger change = 0;
	bool active = false;
	uint32_t serial = 0;
};

// AppKit is already present in Finder. Don't link it into the graphics
// bundle, which is also loaded by programs that don't use AppKit.
NSPasteboard *pasteboard()
{
	Class cls = NSClassFromString(@"NSPasteboard");
	return [cls generalPasteboard];
}

bool onConsole()
{
	struct stat info;
	return stat("/dev/console", &info) == 0 && info.st_uid == getuid();
}

void exchange(Session *session)
{
	if (!session->device)
		return;
	if (!onConsole()) {
		session->active = false;
		return;
	}
	__block NSData *copy = nil;
	dispatch_sync(dispatch_get_main_queue(), ^{
		NSPasteboard *board = pasteboard();
		NSInteger change = board.changeCount;
		if (session->active && session->change != change) {
			NSString *text = [board stringForType:@"public.utf8-plain-text"];
			if (text.length <= limit)
				copy = [text dataUsingEncoding:NSUTF8StringEncoding];
		}
		session->change = change;
		session->active = board != nil;
	});
	if (!session->active)
		return;
	NS_VALID_UNTIL_END_OF_SCOPE NSData *held = copy;
	if (held.length) {
		if (++session->serial == 0)
			++session->serial;
		send(static_cast<const uint8_t *>(held.bytes), held.length, session->serial,
		     [session](const Report &part) {
			     return IOHIDDeviceSetReport(session->device, kIOHIDReportTypeFeature, 0,
			                                 reinterpret_cast<const uint8_t *>(&part),
			                                 sizeof(part)) == kIOReturnSuccess;
		     });
		return;
	}
	auto data = receive([session](Report &part) {
		CFIndex length = sizeof(part);
		return IOHIDDeviceGetReport(session->device, kIOHIDReportTypeFeature, 0,
		                            reinterpret_cast<uint8_t *>(&part), &length) ==
		           kIOReturnSuccess && length == static_cast<CFIndex>(sizeof(part));
	});
	if (data.empty() || !onConsole())
		return;
	NSString *text = [[NSString alloc] initWithBytes:data.data() length:data.size()
	                                       encoding:NSUTF8StringEncoding];
	if (!text)
		return;
	dispatch_sync(dispatch_get_main_queue(), ^{
		NSPasteboard *board = pasteboard();
		// A copy made while the transfer was in flight wins. Remember our
		// own write's change count so the next poll can't echo it.
		if (board.changeCount == session->change) {
			[board clearContents];
			[board setString:text forType:@"public.utf8-plain-text"];
			session->change = board.changeCount;
		}
	});
}

void attached(void *context, IOReturn result, void *, IOHIDDeviceRef device)
{
	auto *session = static_cast<Session *>(context);
	if (!session->device && result == kIOReturnSuccess &&
	    IOHIDDeviceOpen(device, kIOHIDOptionsTypeNone) == kIOReturnSuccess) {
		CFRetain(device);
		session->device = device;
		dispatch_source_set_timer(session->timer, DISPATCH_TIME_NOW, 150 * NSEC_PER_MSEC,
		                          20 * NSEC_PER_MSEC);
		session->active = false;
	}
}

void removed(void *context, IOReturn, void *, IOHIDDeviceRef device)
{
	auto *session = static_cast<Session *>(context);
	if (session->device == device) {
		dispatch_source_set_timer(session->timer, DISPATCH_TIME_FOREVER, DISPATCH_TIME_FOREVER, 0);
		session->device = nullptr;
		IOHIDDeviceClose(device, kIOHIDOptionsTypeNone);
		CFRelease(device);
	}
}
} // namespace

void rgfxStartClipboard()
{
	const char *name = getprogname();
	if (!name || strcmp(name, "Finder") != 0 ||
	    ![[NSBundle mainBundle].bundleIdentifier isEqualToString:@"com.apple.finder"])
		return;
	static dispatch_once_t once;
	dispatch_once(&once, ^{
		// The manager and the serial queue live for the desktop process.
		auto manager = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDManagerOptionIndependentDevices);
		if (!manager)
			return;
		NSDictionary *match = @{
			@kIOHIDVendorIDKey : @0x1234,
			@kIOHIDProductIDKey : @0x5243,
			@kIOHIDPrimaryUsagePageKey : @0xff31,
			@kIOHIDPrimaryUsageKey : @1,
		};
		IOHIDManagerSetDeviceMatching(manager, (__bridge CFDictionaryRef)match);
		auto queue = dispatch_queue_create("reims.clipboard", DISPATCH_QUEUE_SERIAL);
		auto *session = new Session();
		session->timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, queue);
		dispatch_source_set_event_handler(session->timer, ^{
			@autoreleasepool {
				exchange(session);
			}
		});
		dispatch_resume(session->timer);
		IOHIDManagerRegisterDeviceMatchingCallback(manager, attached, session);
		IOHIDManagerRegisterDeviceRemovalCallback(manager, removed, session);
		IOHIDManagerSetDispatchQueue(manager, queue);
		IOHIDManagerActivate(manager);
	});
}
