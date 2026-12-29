#!/bin/bash
#
# Installs Python's extension modules into the app. The project's "Install Python Modules" build phase runs this
# after the app's resources are copied and before its frameworks are embedded and signed.
#
# iOS only loads binaries that are in frameworks. For each module Python.xcframework has for the platform and
# architectures being built, this makes a signed framework in the app's Frameworks directory, and leaves a .fwork
# file naming it in base/lib/python3.x/lib-dynload, which is where Python looks for the module.
#
# This does what install_dylib in the XCframework's build/utils.sh does. That script is not used, because it
# fails when the app's name contains a space.

set -e

XCFRAMEWORK="$PROJECT_DIR/Frameworks/Python.xcframework"
TEMPLATE="$XCFRAMEWORK/build/$PLATFORM_FAMILY_NAME-dylib-Info-template.plist"
APP="$CODESIGNING_FOLDER_PATH"

if [ ! -f "$TEMPLATE" ]; then
    echo "error: Frameworks/Python.xcframework is missing from the project. Create the project again with this version of Ren'Py."
    exit 1
fi

if [ "$EFFECTIVE_PLATFORM_NAME" = "-iphonesimulator" ]; then
    SLICE="$XCFRAMEWORK/ios-arm64_x86_64-simulator"
else
    SLICE="$XCFRAMEWORK/ios-arm64"
fi

# The XCframework has one directory of modules for each architecture.
read -r -a ARCH_LIST <<< "$ARCHS"

if [ ${#ARCH_LIST[@]} -eq 0 ]; then
    echo "error: No architectures are being built."
    exit 1
fi

for ARCH in "${ARCH_LIST[@]}"; do
    if [ ! -d "$SLICE/lib-$ARCH" ]; then
        echo "error: Python.xcframework has no modules for $ARCH on this platform ($SLICE/lib-$ARCH)."
        exit 1
    fi
done

FIRST="$SLICE/lib-${ARCH_LIST[0]}"
PYTHON_LIB=""

for i in "$FIRST"/python3.*; do
    PYTHON_LIB=$(basename "$i")
done

if [ ! -d "$FIRST/$PYTHON_LIB/lib-dynload" ]; then
    echo "error: $FIRST has no Python modules."
    exit 1
fi

if [ ! -d "$APP/base/lib/$PYTHON_LIB" ]; then
    echo "error: The app has no base/lib/$PYTHON_LIB. Update the Xcode project from the Ren'Py launcher."
    exit 1
fi

DYNLOAD="base/lib/$PYTHON_LIB/lib-dynload"

# Remove what an earlier build installed, which may have been for another architecture or Python.
for ORIGIN in "$APP"/Frameworks/*.framework/*.origin; do
    if [ -f "$ORIGIN" ] && grep -q "^base/lib/python3[^/]*/lib-dynload/" "$ORIGIN"; then
        rm -rf "$(dirname "$ORIGIN")"
    fi
done

rm -rf "$APP/$DYNLOAD"
mkdir -p "$APP/$DYNLOAD"

for SOURCE in "$FIRST/$PYTHON_LIB/lib-dynload"/*.so; do
    FILE=$(basename "$SOURCE")
    MODULE=${FILE%%.*}
    FRAMEWORK="Frameworks/$MODULE.framework"

    echo "Installing Python module $MODULE as $FRAMEWORK"

    mkdir -p "$APP/$FRAMEWORK"
    cp "$TEMPLATE" "$APP/$FRAMEWORK/Info.plist"
    plutil -replace CFBundleExecutable -string "$MODULE" "$APP/$FRAMEWORK/Info.plist"
    plutil -replace CFBundleIdentifier -string "$(echo "$PRODUCT_BUNDLE_IDENTIFIER.$MODULE" | tr "_" "-")" "$APP/$FRAMEWORK/Info.plist"

    if [ ${#ARCH_LIST[@]} -eq 1 ]; then
        cp "$SOURCE" "$APP/$FRAMEWORK/$MODULE"
    else
        INPUTS=()

        for ARCH in "${ARCH_LIST[@]}"; do
            INPUTS+=("$SLICE/lib-$ARCH/$PYTHON_LIB/lib-dynload/$FILE")
        done

        lipo -create "${INPUTS[@]}" -output "$APP/$FRAMEWORK/$MODULE"
    fi

    # Python finds the module through the first file, and the module's location through the second.
    echo "$FRAMEWORK/$MODULE" > "$APP/$DYNLOAD/${FILE%.so}.fwork"
    echo "$DYNLOAD/${FILE%.so}.fwork" > "$APP/$FRAMEWORK/$MODULE.origin"

    if [ -f "$FIRST/$PYTHON_LIB/lib-dynload/$MODULE.xcprivacy" ]; then
        cp "$FIRST/$PYTHON_LIB/lib-dynload/$MODULE.xcprivacy" "$APP/$FRAMEWORK/PrivacyInfo.xcprivacy"
    fi

    if [ -n "$EXPANDED_CODE_SIGN_IDENTITY" ]; then
        "${RENPY_CODESIGN:-/usr/bin/codesign}" --force --sign "$EXPANDED_CODE_SIGN_IDENTITY" ${OTHER_CODE_SIGN_FLAGS:-} -o runtime --timestamp=none --preserve-metadata=identifier,entitlements,flags --generate-entitlement-der "$APP/$FRAMEWORK"
    fi
done
