# Protocol / Integration Guide

Start here if you want to use TiMini-Print from your own code. This document is intentionally about usage flow, not catalog internals.

The normal path is:

1. resolve a `PrinterDevice`
2. choose a connector
3. create a `ConnectedPrinter`
4. call `print_file(...)`, `print_text(...)`, `feed(...)`, `retract(...)`, or `send_job(...)`

For package boundaries, read [architecture.md](architecture.md). For profile/model JSON data, read [catalog.md](catalog.md).
For ToPrint media, encodings and passive status handling, see [ToPrint integration](toprint.md).
For XEasyLabel HP6-C media and session handling, see [XEasyLabel integration](xeasylabel.md).

## Mental Model

### Diagnostic log levels

`reporting.ReportLevel` defines the ordered levels
`TRACE < DEBUG < STATUS < WARNING < ERROR`. `ReportMessage.level` is this enum,
not a string; use `message.level.name.lower()` for a textual log record.

`Reporter(sinks, min_level=ReportLevel.DEBUG)` discards messages below its
threshold **before invoking any sink**, including custom sinks. Enable raw
diagnostics explicitly with `min_level=ReportLevel.TRACE`. A sink may further
restrict output but cannot recover messages the reporter discarded.

`StderrSink(min_level=ReportLevel.WARNING)` defaults to warnings and errors.
It omits progress/status events at every threshold; `QueueStatusSink` maps those
events, warnings and errors to the GUI. The default reporter retains all three,
so normal GUI progress does not depend on enabling debug or trace output.

Transfer summaries retain byte/chunk counts, timings and operation names at
`debug`. Selected control-query results, passive waits and malformed replies
can also include `reporting.rx_preview(...)`: at most the first 128 received
bytes, with textual Bluetooth identifiers masked and obvious document
references omitted. These previews summarize operations, not every transport
notification. They are not general anonymization of arbitrary received data.
Runtime flow-control events include the received control frame and, on resume,
the duration of the pause. Selected runtime statuses are logged on change;
identical statuses and unrecognized/incomplete RX samples are summarized at
most once per five seconds, with a suppressed-entry count on the next sample.
Sampling never suppresses reply delivery, status updates or flow transitions.
Known credential replies retain their family-owned redaction, and known MAC
identity records are excluded from raw debug previews.
TX/print-buffer previews and input-file paths use `trace`, which may
contain print content or filenames. Do not automatically attach trace logs to
support reports. The CLI defaults to warnings/errors; `-v` enables debug and
`-vv` also enables trace, configuring both the reporter and its stderr sink.
These levels are not a general anonymization mechanism for arbitrary error
messages or device metadata.

Decoded BLE Device Information stays available in debug, without the endpoint
address. Bluetooth identifiers embedded in its model/revision strings are
masked; unreadable fields retain a failure category rather than native error
text. Connection diagnostics keep transport/channel decisions, exception types
and numeric OS error codes. Full metadata snapshots and native exception text
remain trace-only. `reporting.exception_summary()` and
`reporting.device_metadata_text()` format these explicitly selected diagnostics;
they do not make arbitrary buffers or document data safe to log.

`DocumentRenderer` exposes file read/decode failures as
`rendering.DocumentReadError`, whose text contains a document kind and failure
category, not the source filename or native decoder message. Original errors
are emitted through its optional `reporter` at trace level; native exception
chains are suppressed in the public failure. `PrintJobBuilder` passes its
reporter when constructing the default renderer. An injected renderer keeps
its own reporter configuration. Validation errors and programming errors are
not converted into read failures. Platform loaders/decoders should raise
`OSError` for I/O failures or `DocumentReadError(kind, cause)` chained from
their native decode error.

### Printer sessions

`PrinterDevice` describes one printer as TiMini intends to use it: selected profile, protocol family, protocol variant, image pipeline, runtime settings, paper presets, and optional transport target.

A connector opens a low-level transport connection for that device. The built-in connectors are:

- `BleakBluetoothConnector`
- `SerialConnector`

`connect_printer(device, connector, ...)` combines those pieces into a `ConnectedPrinter`. It opens the connection, prepares any runtime controller required by the selected printer family, and returns the object used by app-level code.

`ConnectedPrinter` owns the active session. Use it for:

- `print_file(...)` for `.png`, `.jpg`, `.pdf`, or `.txt`
- `print_text(...)` for raw text
- `send_job(...)` when you already built a `ProtocolJob`
- `feed()` and `retract()` for manual paper motion
- `print_options(settings)` for the prepared session's selectable print options
- `disconnect()` or `async with` for connection cleanup

Describe print options offline with `describe_print_options(device, settings)`
and after preparation with `printer.print_options(settings)`. `PrintSettings`
holds per-job values; `PrintOptions` describes available choices without I/O
or changing those values. See [the print options API](print-options.md).

Built-in raw connection `send()` accepts only stream bytes: jobs containing
execution steps or `wait_for_completion=True` must use
`ConnectedPrinter.send_job()`. The prepared sender owns those steps and waits,
including when it falls back to a stream write; transport writes alone do not
prove mechanical completion.

## Preview Images

`DocumentRenderer.preview_page(plan, page, device, settings)` returns a
`PreviewPage` with the display PNG, its `width`/`height`, prepared print-body
`raster_width`/`raster_height`, and `page_count`/`page_number`.
The PNG includes the known canvas and horizontal origin for the selected print
recipe. Rendering-side fitting, padding and mirroring stay identical to print
preparation; display composition does not change the raster sent to the encoder.

The canvas uses an exact raster width when specified, otherwise the declared
protocol width, expanded if needed to contain the placed body. The PNG can be
wider than the print body, and its display aspect may differ from printer dots.
These dimensions are not measured physical paper edges or unprintable margins.
Recipe-specific wire footers, page/copy gaps and feed/cut movement are not
synthesized in the preview. A decorative paper frame belongs outside the PNG.

`preview_source_page(...)` shows the original document without printer
transforms. Neither preview PNG is an input to the raster/job builders.

For a prepared connection, pass
`runtime_capabilities=printer.print_capabilities()` to both `preview_page()`
and print/job building. The preview then uses the same negotiated grayscale
fallback and preprocessing as printing. Omitting capabilities retains offline
catalog behavior; previewing never queries the printer or changes settings.

For example, a 128-dot body with a 64-dot left origin on a 192-dot canvas has
`preview.width == 192` and `preview.raster_width == 128`. Its print body remains
128 dots wide.

## Printer Conditions And Failed Operations

Blocking states reported by the printer raise
`timiniprint.printing.PrinterNotReadyError`. Its `reasons` tuple contains
`timiniprint.protocol.PrinterStatusCode` values: `paper_out`, `cover_open`,
`overheated`, `low_battery`, `busy`, `ribbon_error`, `cutter_error`, `not_ready`,
or `printer_error`. Use these stable codes for UI decisions and localization;
`detail` / `str(error)` preserves the family-specific diagnostic message.
An unspecified refusal is not guessed to mean paper out.

Catch this exception around connected print/send/paper-motion operations and
connection preparation. Present the condition as requiring printer attention,
not as a connection failure or program bug. GUI/CLI reporting uses the
`printer_not_ready` warning key and includes the string codes in `reasons`.
CLI still returns a nonzero exit status (2); it did not complete the operation.

A failed print stops subsequent pages/copies, does not automatically retry or
resume, and does not itself disconnect an established session. Some content may
already have printed. Resolve the condition and let the user decide what to
print next. Normal connection cleanup still applies: exiting a context or
failing initial preparation closes the acquired connection.

This does not make every status fatal: family-specific warnings stay warnings.
Missing/malformed replies and timeouts are never `PrinterNotReadyError`;
each family keeps its existing required/optional-reply policy. No new status
queries or retry policy are implied.

V5G maps `A3` status `01`/`09` to `PAPER_OUT`, `04` to `OVERHEATED`, and `08`
to `LOW_BATTERY` (low voltage). These conditions stop the current job. A normal
`A3` received outside the failed job clears the condition; it does not resume
or repeat that job. `D2` and temperature reports remain inputs to density
control, not independent blocking errors.

## Optional BLE Device Information

Ordinary BLE connections read known standard metadata once after connecting,
before printer-family preparation: GAP Device Name (`1800/2A00`), and DIS
manufacturer/model/firmware/hardware/software, Serial Number (`180A/2A25`)
and PnP ID (`180A/2A50`). Missing services/fields are normal; failed reads
are diagnostic only. Values may describe the Bluetooth module rather than
the printer and must not automatically select a protocol. Classic/SPP does
not open an extra BLE link. The full discovered service/characteristic UUID
inventory and properties are logged in DEBUG, without characteristic values.

`timiniprint.transport.bluetooth.read_device_information(client, address)` reads
an already connected Bleak-compatible client. Each
`DEVICE_INFORMATION_CHARACTERISTICS` entry now describes its `service_uuid`,
characteristic `uuid` and `decode` function, not just a UUID string.
The shared `BleDeviceInformation.from_gatt()` decoder consumes raw values/errors
keyed by the full characteristic UUID. Native bridges select the owning service
from these definitions and supply bytes, without copying decoders.
The result is a `BleDeviceInformation` with `values`, `errors`, `service_present`, `address`, and
`read_at`. `service_present` still refers to DIS (`180A`): GAP's device name
can be present when this flag is false. Text fields are UTF-8 strings.
`values["pnp_id"]` contains numeric `vendor_id_source`, `vendor_id`,
`product_id` and `product_version`, decoded from exactly seven bytes
(one source byte and three little-endian uint16 fields). Invalid lengths are
reported as `invalid_length`. DEBUG contains sanitized strings and decoded
PnP fields, not a raw hexadecimal dump.
Reads share one bounded deadline, never write or pair, and propagate
cancellation. A timed-out read ends the sequence without queueing more requests.

`BleakBluetoothConnection.read_device_information()` returns the connect-time
snapshot (or `None` for Classic); it does not race new reads with a print job.

## Print A File Over Bluetooth

```python
from timiniprint.devices import PrinterCatalog
from timiniprint.printing.connected import connect_printer
from timiniprint.printing.settings import PrintSettings
from timiniprint.transport.bluetooth import BluetoothDiscovery, BleakBluetoothConnector

catalog = PrinterCatalog.load()
discovery = BluetoothDiscovery(catalog)

devices = await discovery.scan_devices()
if not devices:
    raise RuntimeError("No supported printers found")

device = devices[0]

async with await connect_printer(device, BleakBluetoothConnector()) as printer:
    await printer.print_file(
        "example.png",
        settings=PrintSettings(blackening=3),
    )
```

This path handles file conversion, rendering, protocol job building, protocol steps, runtime waits, stream chunking, and disconnect cleanup. The caller does not manually pass stream parameters or runtime controllers.

Custom Bluetooth integrations should use `bluetooth_connection_plan(device)`
for connection attempts, rather than enumerate the target's grouped endpoints.
For the single-printer BLE-first workaround, `BluetoothTarget.ble_candidate`
can contain an anonymous, unconfirmed BLE alternative. The connection plan
includes it according to the profile preference; the target's `ble_endpoint`,
`ordered_endpoints(...)`, pairing state and advertisement evidence do not.
The anonymous endpoint also remains independently selectable as a raw target.
Printer config serialization preserves this distinction.

Pairing state belongs to an endpoint, not the grouped printer. An unpaired
Classic endpoint must not force pairing of a BLE sibling with unknown state.
Each connection-plan attempt carries its own `pairing_hint`; the plan-level
value is only an aggregate summary, not a hint to forward to every attempt.
The built-in backend derives the default from the attempted endpoint, after
any endpoint refresh: `paired=False` requests pairing, while `True` or `None`
does not force it. Low-level callers may explicitly supply a boolean hint to
override that choice. A false hint does not prohibit pairing initiated by the
platform for connection security. Endpoint order and fallback are unchanged.

### Prepared sessions and low-level integration

`connect_printer(...)` returns only after identification and preparation have
completed. Use `printer.printer_device()` and `printer.print_capabilities()`
for paper choices and job building, not the discovery-time configuration.
These accessors perform no I/O. Model, geometry and protocol do not change
between jobs on that connection; reconnect performs preparation again.

An adapter which opens its own connection can use:

```python
from timiniprint.printing.connected import ConnectedPrinter
from timiniprint.printing.runtime import prepare_connection_runtime

prepared = await prepare_connection_runtime(selection, connection)
printer = ConnectedPrinter(connection, prepared)
```

The adapter owns cleanup if preparation raises, including cancellation.
Prefer `connect_printer(...)` when possible because it provides that cleanup.
`PreparedPrinter` contains one required `device`, optional `capabilities`, and
the selected `runtime_controller` (possibly `None` for a stateless protocol).
Do not assemble a prepared result around an uninitialized controller.

Low-level API migration:

- `PreparedRuntimeContext` is replaced by the complete `PreparedPrinter` result.
- `ConnectedPrinter` takes `(connection, prepared)`, without a separate device.
- `send_prepared_job` takes `(prepared, connection, job)` and never initializes a runtime.
- File/raster builders take `runtime_capabilities=prepared.capabilities`, not a runtime context.
- Custom controllers implement `prepare(device, session, timeout=...)` and return
  `PreparedPrinter`; separate probe/resolution/capability hooks and implicit
  `adopt_previous` state copying are removed.

The optional `controller=` argument to preparation/`connect_printer` supplies a
fresh bootstrap controller for that connection. A bootstrap selecting another
family must return that family's ready controller and negotiated state.
Connection bindings and stream settings must remain compatible. This is an
integration extension, not permission to probe unrelated Bluetooth devices.

For custom transports, `attach_runtime_controller` owns the attached controller's
lifecycle: detach and stop the previous controller in the event loop that owns
its tasks before installing the replacement. The replacement is already
prepared; do not copy old state or rerun initialization. Attaching `None`
stops and detaches the receiver. Connection initialization hooks belong to the
first attachment, not replacement. Disconnect must also stop the attached
controller and release the transport even if controller cleanup fails.

Expose `connection.active_ble_profile` as the GATT configuration applied to
the active BLE connection, or `None` for Classic/SPP or serial. Preparation
checks that configuration, not the list of discovery endpoints: a successful
SPP fallback is not constrained by an unused BLE profile. Without this
property, preparation rejects a change of BLE profile because the active
bindings cannot be verified.

Cancelling Bluetooth I/O waits for the current worker operation to finish or
reach its timeout before cleanup can close its socket/event loop. Cancellation
is therefore not necessarily immediate and does not undo bytes already sent.
During connection opening, cancellation stops subsequent channel, endpoint,
and BLE-backend fallback; it does not abandon the native call already running.
Custom executor-backed transports must likewise settle worker I/O before
releasing resources; cancelling its asyncio future alone does not stop a thread.

If opening or preparation fails and cleanup also fails, the original exception
is re-raised with a `timiniprint.transport.ConnectionCleanupError` cause. That
marker retains the actual cleanup exception as its own cause. A caller running
a series of attempts must stop on this marker, not on an arbitrary exception
cause: ordinary connection/protocol errors may be chained too. Custom
connectors must use the same contract for a failed open they cannot release.
Use `ConnectionCleanupError.is_cause_of(error)` to recognize the marker through
timeout/cancellation wrappers without treating ordinary causes as cleanup failures.

If the caller cancels `connect_printer()` during preparation-failure cleanup,
cleanup is still awaited, then cancellation takes precedence over the preparation
error. A failed close remains visible in the cancellation's cleanup-error cause.

### BLE Write Control

Custom BLE adapters must retain notification-channel identity. A profile's
`control_notify_char_uuid` is a separate flow-control channel: subscribe when
present and deliver its bytes to `RuntimeController.handle_control_notification`,
not `handle_notification` or printer-reply waiters. Report a successful
subscription through `session.can_observe_control_notifications()`. Failure
to subscribe to a present control characteristic must fail connection setup.
Notifications received before runtime attachment must retain their channel
during replay.

Immediately before **each physical GATT write**, after applying host/profile bounds, await
`controller.before_write(session, size=len(chunk), timeout=timeout)`.
This applies to payload, protocol-step, control-packet and bulk writes.
None permits that size. A positive integer permits only that many bytes,
bounded by the proposed size; shorten the next write and advance by its actual
length without dropping the remainder. This lets a runtime apply a payload
limit negotiated while waiting for permission. Reject other return values.
An exception stops sending; do not invent a credit, retry a failed write or
refund its permission. Credit interpretation belongs to the runtime, never
the adapter. The default hooks do nothing, preserving other families' behavior.
Classic/SPP writes do not use these BLE hooks.

Deliver ordinary BLE bytes through
`controller.handle_ble_notification(session, payload, source=channel_id)`.
Use one stable, opaque ID per characteristic instance throughout this connection,
including early replay; do not use a printer MAC address as that ID. The default
implementation uses the ordinary stream handler. Channel-aware controllers keep
their incremental decoders separate. Dedicated control channels still use
`handle_control_notification`. Preserve initial notifications until first runtime
attachment rather than expiring them as recent reply history. The built-in
adapter bounds that backlog to 64 KiB and 1024 records; overflow fails attachment
instead of silently discarding credits or partial metadata.

For enabled standard or bulk flow control, use the profile's
`flow_resume_timeout_s` when set, independently of the operation/command-ACK
timeout. V5X allows up to 600 seconds per buffer pause before failing the
pending send; it resumes at the next unsent chunk without replaying data.
This is a host-side limit, not a firmware timing requirement or a longer ACK
deadline. Chunk sizes, pacing and print-completion policy are unchanged.

## Choose A Bluetooth Printer

Use `scan_devices()` when you want printable devices that TiMini can resolve automatically.

```python
devices = await discovery.scan_devices()
```

Use `resolve_device(...)` when you want one specific discovered Bluetooth device by name or address.

```python
device = await discovery.resolve_device("AA:BB:CC:DD:EE:01")
device = await discovery.resolve_device("X6H-ABCD")
```

`BluetoothDiscovery` scans hardware. `PrinterCatalog.detect_device(...)` does not scan; it only maps a known advertised name/address to a `PrinterDevice`. Use catalog detection when another platform already scanned Bluetooth for you.

NIIMBOT D11 uses the runtime-selected `d11_auto` task. Connect first and use
`printer.printer_device()` for direct job building: negotiated versions 1/2 select
`d110`, and other or unavailable versions select `d11_v1`. D11S and the explicit
`niimbot_d11` profile keep the older task. `PrinterProtocol` alone cannot
negotiate an unresolved task.

Prepared NIIMBOT sessions start idle heartbeat after configuration, with up to
500ms for the reply followed by two seconds between exchanges, while the
application event loop is running. It is suspended for printing, including
completion waits and continuation pages, and stopped on disconnect. Missing
heartbeat replies are diagnostic warnings, not a reason to close the link.
Runtime snapshots include `heartbeat_active`, `heartbeat_missed_replies` and
`heartbeat_status` (raw DD/D9 status levels, not battery percentages).

## Known Model Or Serial Target

Use this path when Bluetooth discovery is not involved and you already know the model/profile.

```python
from timiniprint.devices import PrinterCatalog, SerialTarget
from timiniprint.printing.connected import connect_printer
from timiniprint.transport.serial import SerialConnector

catalog = PrinterCatalog.load()
device = catalog.device_from_profile(
    "a200",
    transport_target=SerialTarget("/dev/rfcomm0"),
)

async with await connect_printer(device, SerialConnector()) as printer:
    await printer.print_file("example.pdf")
```

`SerialConnector.connect()` opens the port immediately. The same port remains
open for setup, request/reply steps, unsolicited status and subsequent jobs
until disconnect or context exit. Serial and Classic/SPP expose the same
generic query/passive-reply operations to runtime controllers; adapters do not
interpret printer commands. Classic reception is available on Linux, Windows
and macOS, not only BLE. Repository print connections also expose
`await check_connection()`: it raises a stored transport failure or known
closed state without writing, querying or reconnecting. This works independently
of notification/reply support; it is not a printer ACK or an active reachability
test. Native disconnects must still be forwarded by the adapter. Minimal
external send-only connections remain supported, but need this optional
extension to report failures during idle runtime waits.

Serial output is drained with a bounded wait before a payload send returns;
this is not confirmation of printer-side completion.

The CTP500 recipe (`instaprint_core` / `ctp500`) has no confirmed physical
completion reply. It uses a passive byte-count-based drain estimate after a
completed job, or before disconnecting after a successful manual feed. Failed
or cancelled sends do not start a cleanup wait; disconnecting an active send
aborts that scope instead of starting a parallel drain. Concurrent CTP500
sends on one connection are rejected, not interleaved.

The 12 KiB buffer estimate, 2 KiB/s rate and one-second margin, capped at seven
seconds, come from [one CTP500BL hardware report](https://github.com/Dejniel/TiMini-Print/pull/52),
not firmware-reported capacity or an ACK. Optional passive reply observation
detects transport errors but never treats arbitrary bytes as completion.
Stored transport state is checked before and after the wait, including
write-only BLE; fallback sleep is not interrupted immediately by link loss.
BLE pacing is 70 ms per chunk of up to 180 bytes for this recipe only.

Use the connector for normal printing. Low-level serial construction takes a
`SerialTarget` and an explicit `StreamProfile`, not a `PrinterDevice`;
`SerialConnector.connect(device)` supplies those existing device settings.
Raw tooling can defer reception until installing a data observer. That observer
and a printer runtime cannot own the same receive path together. A timed-out
native open remains owned until it returns and can be closed; a timeout does
not authorize abandoning a live worker or port.

For normal user-selected models prefer `device_from_model(...)` or an exported printer config. `device_from_profile(...)` is useful for diagnostics and low-level integration where you intentionally bypass model metadata.

## Print Text

```python
async with await connect_printer(device, BleakBluetoothConnector()) as printer:
    await printer.print_text("Hello from TiMini")
```

`print_text(...)` uses the same text converter and print pipeline as a temporary `.txt` file.

Long text is split into bounded raster chunks for rendering and preview, but those chunks form one continuous print flow. Intermediate chunks do not add the page-positioning commands used between PDF pages.

A preset's fixed raster-height limit also applies to already placed or merged
pages. Overflow raises `ValueError` before protocol encoding; text chunks are
not automatically paginated across separate labels.

## Paper Choice

For high-level file printing, select paper through `PrintSettings.paper_preset_key`.

```python
from timiniprint.printing.settings import PrintSettings

settings = PrintSettings(paper_preset_key="plain_384r")
await printer.print_file("label.png", settings=settings)
```

The key must be one of the paper preset keys supported by the device profile. The preset controls render width and any protocol-side paper recipe. Do not pass low-level `paper_mode` from GUI, CLI, or normal file-printing code.

See [catalog.md](catalog.md) for the data model behind paper presets.

Each `PaperPreset` also exposes optional `nominal_width_mm`,
`nominal_height_mm`, and `standard_format` for presentation. These describe
physical stock, not print area; label height excludes the gap. `None` means
unspecified (including continuous-roll height). Do not derive missing values
from raster dimensions. These fields do not change print geometry or commands.

V5X devices with the `gray_label` protocol variant use start mode `03` for
grayscale on tag media. Plain grayscale keeps mode `02`, and monochrome tags
keep mode `01`. Select media through the existing paper presets; this variant
does not change pixel packing or add a separate UI image mode.

V5X BLE raster writes use a ceiling of 480 bytes for monochrome and 384 bytes
for grayscale (including gray-label mode), with 30 ms pacing and buffer
pause/resume handling. The runtime selects the ceiling for each page; the
transport clamps it to the bulk writer's reported payload limit. If that
limit is unavailable, the fallback is the negotiated ATT MTU minus 8 bytes
(the usable ATT payload minus 5). Other families retain their own limits.

V5X A1 fault statuses fail an active print with `PrinterNotReadyError`, even
when the task simultaneously reports idle or completion waiting is disabled.
The first fault remains attached to that job; a later normal status does not
turn a partial print into success. A caller may explicitly start a new job,
which requires fresh A9 acceptance; cached A1 from a previous attempt is not
a permanent retry barrier. The failed job is never replayed automatically.
Completion remains passive;
the literal A3 status query sent after B2 is a separate exchange.

## Available Print Controls

Connect first, then query the resolved device and live capabilities. Do not
maintain a separate list of printer families in a GUI:

```python
from timiniprint.protocol import PrinterProtocol
from timiniprint.raster import PixelFormat

device = printer.printer_device()
capabilities = printer.print_capabilities()
protocol = PrinterProtocol(device)
paper_key = device.profile.default_paper_preset.key
formats = protocol.supported_pixel_formats(
    paper_preset_key=paper_key, runtime_capabilities=capabilities,
)
adjustments = protocol.supported_print_settings(
    paper_preset_key=paper_key, runtime_capabilities=capabilities,
)
can_feed = protocol.supports_paper_motion("feed")
can_retract = protocol.supports_paper_motion("retract")
```

`formats` describes input pixel formats, not user-facing codec names. Re-query
it when the selected paper changes. When the user chooses a format, pass it as
`pixel_format` to `supported_print_settings(...)` as well. The returned keys
are `blackening` and/or `text_mode` when those printer adjustments are
implemented. Rendering controls such as rotation, trimming and monochrome
dithering are separate; they do not require printer commands.

High-level printing uses a single `PrintSettings.image_mode`:
`grayscale`, `atkinson`, `floyd_steinberg`, `bayer_4`, `bayer_8` or
`threshold`. Omitting it prefers grayscale when available, otherwise Atkinson.
The GUI presents these in one **Dithering** list without an Automatic entry.
Grayscale does not run a monochrome dither algorithm.

The ordinary V5G recipe supports monochrome `A2` rows and defaults to Atkinson.
Grayscale `CF` blocks require a different recipe and are not offered by this
implementation. This does not change grayscale support in V5X or V5C.

```python
from timiniprint.printing.settings import ImageMode, PrintSettings

settings = PrintSettings(paper_preset_key=paper_key)
modes = settings.available_image_modes(device, runtime_capabilities=capabilities)
# Preferred choice is modes[0]. Keep a user's explicit choice while supported.
settings.image_mode = modes[0]
pipeline = settings.resolve_image_pipeline(device, runtime_capabilities=capabilities)
adjustments = protocol.supported_print_settings(
    paper_preset_key=paper_key, pixel_format=pipeline.default_format,
    runtime_capabilities=capabilities,
)
await printer.print_file("photo.png", settings=settings)
```

Recompute available modes after connection preparation and paper changes. Pass
the prepared capabilities to previews and job building too. Unknown capabilities
mean catalog-only choices; recipes requiring negotiated data still require a
prepared session. An explicit unsupported mode raises `ValueError`; an existing
runtime grayscale rejection keeps the protocol's monochrome fallback.

Integration migration: replace `PrintSettings.dither_mode` with `image_mode`
(`none` becomes `threshold`), and replace `PrintSettings.pixel_format_override`
with `image_mode="grayscale"` or a monochrome algorithm. There are no constructor
aliases. Low-level `DitherMode`, `PixelFormat` and `PrinterProtocol` format/codec
parameters are unchanged. `image_encoding_override` remains an expert codec
constraint, not another user-facing selector.

Prepared-raster helpers choose only among supplied raster formats; they never
convert BW1 into grayscale or apply dithering again. A rendered page's explicit
pipeline remains authoritative when its protocol job is built.

The CLI exposes the same values as `--image-mode`, e.g.
`--image-mode grayscale` or `--image-mode atkinson`.

These capability methods do not send anything. `print_capabilities()` returns
information already collected by the live session; it replaces the former
`raster_capabilities()` method. Integrations must update that call; there is no
compatibility alias. A `None` result means no additional runtime restrictions
were reported, not that the printer has no capabilities.

## Build A Job Without Sending

Use `PrintJobBuilder` only when you want to build file-based `ProtocolJob` objects yourself.

```python
from timiniprint.printing.builder import PrintJobBuilder
from timiniprint.printing.settings import PrintSettings

builder = PrintJobBuilder(device, settings=PrintSettings(blackening=4))
job = builder.build_from_file("example.png")
```

Use `iter_page_jobs(...)` to process independent document pages incrementally.

```python
for page in builder.iter_page_jobs("document.pdf"):
    await printer.send_job(page.job)
```

If you later send these jobs through TiMini transport, use `ConnectedPrinter.send_job(...)` so runtime completion waits and step execution are applied. Built-in low-level connections accept only stream-only jobs directly.

## Build From Raster Data

Use `PrinterProtocol` when you already have raster data and do not want the repo file/rendering pipeline.

```python
from timiniprint.protocol import PageFlow, PrinterProtocol
from timiniprint.raster import PixelFormat, RasterBuffer, RasterSet

raster = RasterBuffer(
    pixels=[1] * 64,
    width=8,
    pixel_format=PixelFormat.BW1,
)
raster_set = RasterSet.from_single(raster)

job = PrinterProtocol(device).build_job(
    raster_set,
    is_text=False,
    blackening=3,
)
```

`PrinterProtocol` is stateless packet building. It does not connect to hardware and does not create runtime controllers.

Pass pixels in their intended orientation, with rendering-side paper layout
already applied. `PrinterProtocol.build_job()` does not apply the preset's
source rotation or rendering-side top/trailing padding. For padding and mirroring, prefer
`timiniprint.printing.raster_job.build_raster_page_job(device, raster_set,
is_text=False, settings=settings)`. This helper applies the selected preset's
layout, but does not rotate, rescale or dither the supplied pixels.

Before splitting a continuous raster into several jobs, check
`PrinterProtocol(device).requires_contiguous_raster_for_continuous_pages(paper_preset_key=...)`.
Pass the selected paper key; omitting it queries the profile's default medium.
If true, join compatible content fragments with `RasterSet.concatenate_vertical(...)`
before applying paper layout and building one job. `PrintJobBuilder` already
handles continuous text without requiring the caller to join its render chunks.
Otherwise, pass `page_index`, `page_count`, and `page_flow=PageFlow.CONTINUOUS`
for every chunk. The default `PageFlow.PAGED` treats pages as independent;
do not join independent PDF pages into one raster.

### Phomemo Sessions

Phomemo BLE uses FF02, notification subscriptions across discovered services,
and a runtime-owned write-credit window. Print Master keeps its separate BLE
profile and runtime. SPP selection, raster recipes and page-completion policies
are unchanged. See [Phomemo BLE integration](phomemo-ble.md) for startup,
payload limits and custom-adapter requirements.

Connection preparation reads device information through the connection's
query/reply interface; the runtime does not select or require a particular
transport. Missing optional firmware, battery or feature replies do not block
printing. Recipes that need a serial number for raster selection require its
reply before preparation completes.

Pass `printer.print_capabilities()` to builders as `runtime_capabilities`, just
as for other prepared printers. The snapshot is immutable; later status
notifications update runtime diagnostics, not an already prepared job.
Reported grayscale or double-DPI flags do not automatically enable an encoder.
Print Master recipes have their own reply format and do not use Phomemo startup.

### Phomemo Compact Raster Input

Phomemo M02/T02 accept up to 384 content dots; M02S/M02 Pro accept up to
576 at 300 dpi. Pass the content raster without the four blank top rows:
the encoder adds them once per physical page, not per continuous render chunk.
The local completion delay uses the transmitted raster height, including these rows;
it is an estimate, not a printer acknowledgement. M02S/M02 Pro label rolls are padded on the left
to their respective wire widths of 588/583 dots.
Partial bytes are zero-filled without resizing or reversing the image.

These profiles use compact density levels 1..4, mapped to wire density and
its coefficient. Their low/middle/high defaults select levels 1/2/4. Setup
occurs on the first page and two separate feed packets finish the document.
Do not append the alternative `1F F0` footer or initialize each continuous
render chunk independently.

## Custom Connector

A custom connector lets you reuse TiMini protocol logic without using the built-in Bluetooth stack. It must connect using a `PrinterDevice` and return a connection with `send(job)` and `disconnect()`. The basic `send(job)` operation is the stream-only fallback used when a job has no execution steps.

```python
from timiniprint.devices import PrinterCatalog
from timiniprint.printing.connected import connect_printer


class MyConnection:
    def __init__(self, raw_link, device):
        self._raw_link = raw_link
        self._device = device

    async def send(self, job):
        await send_payload_over_my_link(
            self._raw_link,
            payload=job.payload,
            chunk_size=self._device.profile.stream.chunk_size,
            delay_ms=self._device.profile.stream.delay_ms,
        )

    async def disconnect(self):
        await self._raw_link.close()


class MyConnector:
    async def connect(self, device):
        raw_link = await open_my_link(device.transport_target)
        return MyConnection(raw_link, device)


catalog = PrinterCatalog.load()
device = catalog.device_from_profile("x6h")

async with await connect_printer(device, MyConnector()) as printer:
    await printer.print_file("example.png")
```

For full support of runtime-sensitive families, the connection may also implement optional methods from `RuntimeProbeConnection` in `timiniprint.transport.base`, such as `send_control_packet(...)`, `query_control_packet(...)`, `wait_for_reply(...)`, `wait_for_notification(...)`, and `send_control_packet_wait_notification(...)`. If they are missing, runtime-sensitive families degrade or fail according to their controller.

`wait_for_reply(...)` is the transport-neutral passive receive operation used by protocol steps and completion controllers. A Classic SPP connection reads from its socket; a BLE connection can satisfy the same operation through notifications. `wait_for_notification(...)` remains available for controllers whose behavior is specifically tied to BLE notification state.

Raw transaction operations are declared by `ControlConnection`, shared with
profile-free probing. `RuntimeProbeConnection` adds print-job sending, runtime
controller ownership, bulk writes and BLE-specific passive waits; probe
connections do not need those print-session operations.

Deliver received bytes to an attached runtime controller before evaluating
pending reply predicates, so they can use the controller's updated state.
When `device.ble_transport_profile.gatt_layouts` is nonempty, select the first
complete declared layout in list order, within one service instance. An explicitly
empty `notify_char_uuid` declares a write-only layout: the write must still match
that service and characteristic, with no generic fallback. Nonempty reply UUIDs
remain mandatory notify/indicate endpoints. Subscribe
its explicit reply characteristic and optional control channel from that same
service; do not mix partial layouts or use generic endpoint fallback.
Retain the selected characteristic instance for subscribing and unsubscribing;
resolving its UUID again can select another instance with the same UUID.
Otherwise, `required_write_char_uuid`, when set, forbids fallback to another
writer; a matching writer can belong to any discovered service.
With `notify_all_services=True`, subscribe every discovered notify/indicate
characteristic, retaining actual instances even when UUIDs repeat. Otherwise,
honor `notify_service_uuids` when nonempty: subscribe to every
notify/indicate characteristic in those services, not just the primary UUID.

`ProtocolStep.query(...)` and `ProtocolStep.wait(...)` can set
`reply_required=True`. A missing or rejected reply then fails the job before
the next step; repeated queries first use their configured polling budget.
Such jobs cannot fall back to unchecked stream-only sending. NIIMBOT requires
setup, page and print-end acknowledgements as well as its task-specific
completion confirmation. Its runtime retains early page-index notifications,
reassembles fragmented replies and reports printer faults separately from
transport errors. Other families retain their existing required/optional policy.

Eleph Label preparation reads the optional JX information record to select
ESC or TSPL, bitmap compression and geometry before rendering. Missing
information keeps the selected profile; saved command mode and media settings
are never rewritten. Optional pre-send status reads and passive error records
use `PrinterNotReadyError` for confirmed printer faults. An incomplete
fixed-length reply disables further queries for that connection, not printing,
so a late information record cannot be mistaken for status. These jobs have no
documented physical-completion acknowledgement. Reprint prompts are diagnostic;
they do not trigger automatic replay.

Luck normal/A4 jobs require density acknowledgement, a usable status reply and
confirmed finalization. Control queries wait up to 3 seconds; finalization
waits up to 70 seconds, or 120 seconds for Lujiang A4. These are response
timeouts, not fixed delays. Optional paper-setting replies retain their wait
without aborting the job on a missing ACK; A2/A2H paper selection does not read
a reply. Keep the full `ProtocolJob.steps`: sending only its payload bypasses
these transaction rules. Reported printer faults raise `PrinterNotReadyError`;
missing required replies raise `ProtocolReplyError`.
Normal status faults preserve all reported conditions, including both
overheat bits. Charging and the unused high bit do not block a new job.

Luck normal presets include black-mark and tattoo media. Black-mark positioning
keeps the selected variant's paper command and page-marker policy; tattoo uses
paper `0x40`, the profile's trailing feed and no label markers. D80 tattoo uses
the local `0x40` recipe without serial-range heating overrides. These media use
the same raster encoders and reply contracts as the existing jobs.

LuckP A41 reads firmware during connection preparation. Normalized versions
below `1.26` use density `0..2` (default 1); versions at or above it use
`1..15` (default 8) and speed `0..8` (default 4). The firmware gate compares
text, not semantic versions. No reply keeps the initial density `0..15`
(default 7) with speed disabled and emits a warning. Build jobs from the
returned `PreparedPrinter.device` to use these negotiated defaults. An enabled
speed command requires its own `OK`-prefix acknowledgement. A42 does not probe
firmware and remains at density `0..2` without a speed command.

## Editable Printer Configs

Use printer configs when you want an explicit, editable runtime device instead of auto-detection every time.

```python
from pathlib import Path
import json

from timiniprint.devices import PrinterCatalog

catalog = PrinterCatalog.load()
device = catalog.detect_device("MX10-ABCD", "AA:BB:CC:DD:EE:59")
if device is None:
    raise RuntimeError("Printer profile not detected")

printer_config = catalog.serialize_printer_config(device)
Path("printer.json").write_text(
    json.dumps(printer_config, indent=2) + "\n",
    encoding="utf-8",
)

loaded = json.loads(Path("printer.json").read_text(encoding="utf-8"))
manual_device = catalog.device_from_printer_config(loaded)
```

Model-based configs keep `model_key` as the fallback, so deleting an override falls back to the catalog model. Raw profile-based configs are possible for diagnostics, but they do not carry model detection metadata.

All exports use schema `timiniprint/printer-config/v3`. An unlisted profile is
embedded as editable `profile` data, without a `model_key` or catalog lookup on
restoration. V3 distinguishes automatic `left_padding_px: null` from an explicit
left origin (`0`). Only the current schema is accepted; older configurations
are rejected without migration.
Configs also preserve an optional
`device.preparation_recipe`: a runtime policy ID, not a live controller or
cached session. The runtime factory must implement that policy; unsupported
IDs fail before connection instead of falling back to another preparation.

Bluetooth endpoint `manufacturer_data` is a JSON array of hexadecimal strings,
including the two-byte company identifier in each raw advertising block.
Loading the config restores `tuple[bytes, ...]`; a missing field defaults to an
empty tuple. Other endpoint metadata is preserved unchanged.

## Debug A Protocol Job

Use the tool version when you need to compare packet structure or image encoding without connecting to hardware.

```bash
python3 tools/debug_protocol_job.py --model mx10 --text "test" --out job.json
python3 tools/debug_protocol_job.py --runtime-preset mx06 --text "test" --image-encoding v5g_dot --out job.json
```

`--profile` and `--runtime-preset` intentionally use internal catalog keys. Prefer `--model` or `--printer-config` unless you are debugging catalog internals.
