#!/usr/bin/env python3
"""Generate a minimal, dependency-free Xcode project with stable identifiers."""
from pathlib import Path
import hashlib

root = Path(__file__).resolve().parent
def uid(name):
    return hashlib.sha256(name.encode()).hexdigest()[:24].upper()
def ref(name):
    return uid(name)
objects = []
def add(name, value):
    objects.append(f'{ref(name)} = {{ {value} }};')
files = sorted((root / "Photos").glob("*.swift"))
for file in files:
    add(file.name, f'isa = PBXFileReference; lastKnownFileType = sourcecode.swift; path = {file.name}; sourceTree = "<group>";')
    add("build-" + file.name, f'isa = PBXBuildFile; fileRef = {ref(file.name)};')
add("plist", 'isa = PBXFileReference; lastKnownFileType = text.plist.xml; path = Info.plist; sourceTree = "<group>";')
add("product", 'isa = PBXFileReference; explicitFileType = wrapper.application; path = Photos.app; sourceTree = BUILT_PRODUCTS_DIR;')
add("sources", f'isa = PBXGroup; children = ({",".join(ref(f.name) for f in files)},{ref("plist")}); path = Photos; sourceTree = "<group>";')
add("products", f'isa = PBXGroup; children = ({ref("product")}); name = Products; sourceTree = "<group>";')
add("root", f'isa = PBXGroup; children = ({ref("sources")},{ref("products")}); sourceTree = "<group>";')
add("source-phase", f'isa = PBXSourcesBuildPhase; buildActionMask = 2147483647; files = ({",".join(ref("build-"+f.name) for f in files)}); runOnlyForDeploymentPostprocessing = 0;')
add("resource-phase", 'isa = PBXResourcesBuildPhase; buildActionMask = 2147483647; files = (); runOnlyForDeploymentPostprocessing = 0;')
add("framework-phase", 'isa = PBXFrameworksBuildPhase; buildActionMask = 2147483647; files = (); runOnlyForDeploymentPostprocessing = 0;')
settings = 'SDKROOT = iphoneos; IPHONEOS_DEPLOYMENT_TARGET = 17.0; SWIFT_VERSION = 5.0; CLANG_ENABLE_MODULES = YES;'
target_settings = 'PRODUCT_BUNDLE_IDENTIFIER = family.huckaby.photos; PRODUCT_NAME = Photos; PRODUCT_MODULE_NAME = PhotosClient; INFOPLIST_FILE = Photos/Info.plist; TARGETED_DEVICE_FAMILY = "1,2"; CODE_SIGN_STYLE = Automatic; SWIFT_EMIT_LOC_STRINGS = YES;'
for scope in ["project", "target"]:
    for config in ["Debug", "Release"]:
        flags = 'SWIFT_OPTIMIZATION_LEVEL = "-Onone"; DEBUG_INFORMATION_FORMAT = dwarf;' if config == "Debug" else 'SWIFT_OPTIMIZATION_LEVEL = "-O"; DEBUG_INFORMATION_FORMAT = "dwarf-with-dsym";'
        add(scope+config, f'isa = XCBuildConfiguration; name = {config}; buildSettings = {{ {settings} {target_settings if scope=="target" else ""} {flags} }};')
    add(scope+"configs", f'isa = XCConfigurationList; buildConfigurations = ({ref(scope+"Debug")},{ref(scope+"Release")}); defaultConfigurationIsVisible = 0; defaultConfigurationName = Release;')
add("target", f'isa = PBXNativeTarget; buildConfigurationList = {ref("targetconfigs")}; buildPhases = ({ref("source-phase")},{ref("framework-phase")},{ref("resource-phase")}); buildRules = (); dependencies = (); name = Photos; productName = Photos; productReference = {ref("product")}; productType = "com.apple.product-type.application";')
add("project", f'isa = PBXProject; attributes = {{ LastUpgradeCheck = 2600; }}; buildConfigurationList = {ref("projectconfigs")}; compatibilityVersion = "Xcode 14.0"; developmentRegion = en; knownRegions = (en,Base); mainGroup = {ref("root")}; productRefGroup = {ref("products")}; projectDirPath = ""; projectRoot = ""; targets = ({ref("target")});')
project = root / "Photos.xcodeproj"
project.mkdir(exist_ok=True)
(project / "project.pbxproj").write_text('// !$*UTF8*$!\n{\narchiveVersion = 1;\nclasses = {};\nobjectVersion = 56;\nobjects = {\n' + '\n'.join(objects) + f'\n}};\nrootObject = {ref("project")};\n}}\n')
print(project)
