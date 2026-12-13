# PeriPage A40 SD

`peripage_a40_sd` implements the native PeriPage raster protocol for the
203 dpi **PPG A40 SD**. It is separate from the Luck/D80 profile whose marketing
aliases include `PeriPage_A40`.

## Select the model explicitly

Check the printer's self-test for the `SD` firmware suffix. The advertised
`PPG_A40_…` name does not reliably distinguish print resolution, so this model is
manual-only. A40 HD, A40+, sheets, labels, and BLE printing are not verified by
this profile. Start with a short job on continuous thermal roll paper.

In the GUI, enable **Show unknown**, choose the printer's regular Bluetooth
endpoint (without `_BLE`), and select **peripage_a40_sd — PPG A40 SD** under
**Treat as model**. Connect, choose a file, and print.

For the CLI, replace the example Bluetooth name with your printer's name:

```sh
python timiniprint_command_line.py --bluetooth PPG_A40_ABCD --printer-model peripage_a40_sd image.png
```

Windows can also expose a paired printer as an outgoing Bluetooth serial port.
Check its assigned port before using the serial route:

```sh
python timiniprint_command_line.py --serial COM11 --printer-model peripage_a40_sd image.png
```

The roll preset is 1728 pixels wide at 203 dpi. Darkness values 1–5 map directly
to the native density command. Images use MSB-first raster rows, with one bit
per black dot and at most 255 rows per bitmap block. Continuous render fragments
share initialization and finalization; independent pages start fresh. The end
of a page feeds 80 dots (about 10 mm) before the end-of-print command.

## Evidence and limits

This implementation uses TiMini Print's existing GS v 0 bitmap builder and an
independently written command wrapper based on public protocol documentation:

- [A40 SD XPP protocol documentation](https://codeberg.org/djibian/printer-driver-peripage-a40/src/branch/main/XPP-protocol.md)
- [peripage-python](https://github.com/bitrate16/peripage-python)

No manufacturer code, binaries, or third-party implementation code are included.
The `10 FF 20 F1` read-only firmware query and an image print were verified on
a PPG A40 SD running V1.4.5_SD, advertised as `PPG_A40_…`, over a paired Windows
Bluetooth serial port. The owner confirmed that a small penguin printed clearly
on continuous thermal roll paper. The test used darkness 3, 300-byte transport
chunks with a 20 ms delay, and a 400-pixel image centered on the 1728-pixel raster.
The Luck/D80 profile had previously sent data without producing a print.
Successful transport writes alone do not prove that paper printed; this family
does not invent an acknowledgement or completion query.
