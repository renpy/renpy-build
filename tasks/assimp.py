from renpybuild.context import Context
from renpybuild.task import task


@task(kind="host", platforms="all")
def download(c: Context):
    c.clean("{{ tmp }}/source/assimp")
    c.chdir("{{ tmp }}/source")

    c.clone("https://github.com/assimp/assimp", "--branch v5.4.3")

    c.chdir("assimp")
    c.patch("assimp.diff")


@task(platforms="all")
def build(c: Context):
    c.clean()

    c.env("CXXFLAGS", "-Wno-unknown-pragmas {{CXXFLAGS}}")

    if (c.arch == "wasm") or ("clang++-22" in c.environ.get("CXX", "")):
        c.env("CXXFLAGS", "{{CXXFLAGS}} -Wno-nontrivial-memcall")

    if c.platform == "web":
        # Assimp uses exceptions even when probing valid model formats.
        c.env("CXXFLAGS", "{{CXXFLAGS}} {{ web_exception_flags }}")

    c.run("""
        {{ cmake_configure }} {{ cmake_args }}
        -DCMAKE_INSTALL_PREFIX={{install}}
        -DCMAKE_CXX_STANDARD=17
        -DBUILD_SHARED_LIBS=0
        -DASSIMP_NO_EXPORT=ON
        -DASSIMP_BUILD_TESTS=OFF
        -DASSIMP_BUILD_ZLIB=OFF
        -DASSIMP_BUILD_ALL_IMPORTERS_BY_DEFAULT=OFF
        -DASSIMP_BUILD_GLTF_IMPORTER=ON
        -DASSIMP_BUILD_STL_IMPORTER=ON
        {{ tmp }}/source/assimp
        """)

    try:
        c.run("cmake --build .")
    except Exception:
        c.run("cmake --build . -j 1 -v")

    c.run("cmake --install .")
