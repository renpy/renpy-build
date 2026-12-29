Tars
====

This directory is for source files too big (or too poorly licensed) to go
into github. Python is not among them: the build downloads the Python
archives it needs into ``tmp/tars/`` by itself. Right now, this directory needs:

Xcode
-----

* MacOSX12.3.sdk.tar.bz2

Created as described at https://github.com/tpoechtrager/osxcross#packaging-the-sdk .
This old version is required to ensure that Ren'Py runs on older versions of
macOS.

* iPhoneOS.sdk.tar.gz
* iPhoneSimulator.sdk.tar.gz

Run ./ios_toolchains.sh /path/to/Xcode.app
to package the device and simulator SDKs. The current iOS build uses SDK 27.1
with an iOS 15.0 minimum deployment target.

Android NDK
-----------

* android-ndk-r27c-linux.zip

Downloaded from https://developer.android.com/ndk/downloads .

ANGLE
-----

* angle-x64-2026-12-06.zip

Downloaded from https://github.com/mmozeiko/build-angle/releases/tag/2026-12-06 ,
a weekly automated Windows build of ANGLE. Only libEGL.dll and libGLESv2.dll
are used. To update, download a newer angle-x64-<date>.zip, change
``version`` in tasks/angle.py to match, and update the ANGLE version and
git hash in the comment above it (``strings libGLESv2.dll | grep 'ANGLE '``).

Live2D Cubism SDK for Native
----------------------------

* CubismSDKforNative-5-r.5.zip

Downloaded from https://www.live2d.com/en/download/cubism-sdk/ .

Steamworks SDK
--------------

* steamworks_sdk_160.zip

Downloaded from https://partner.steamgames.com/doc/sdk , which is only
available to Steam partners. Ren'Py will build without the Steamworks
SDK.
