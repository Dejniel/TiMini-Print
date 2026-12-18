# Third-party notices

TiMini-Print generates one platform-specific license document from the dependencies installed in the current environment. Release executables embed this document at build time, while source runs generate it on demand. It contains an exact component manifest followed by the project license and complete third-party license texts, including pypdfium2's `BUILD_LICENSES` content for PDFium and its bundled dependencies.

Where an installed wheel omits its license file, known release texts stored in `licenses/` provide offline fallbacks. During executable builds, the generator can also retrieve a missing text from an official URL for the installed version's release tag. The embedded document records that URL and the source text's SHA-256 digest. Missing or unavailable license texts still fail the build; dependency versions are not restricted merely to match the offline copies. Normal application calls never download license texts. Run the executable with `--licenses`, or use the `Licenses` link in the GUI, to display the complete document.

The presence of a notice does not imply endorsement by a component's authors.
