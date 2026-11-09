{
  pkgs ? import <nixpkgs> { },
}:
pkgs.mkShell {
  packages = with pkgs; [
    python312
    uv
    portaudio
    quickshell        # the face (face/shell.qml)
    qt6.qtshadertools # qsb, to rebuild face/shaders
  ];
  LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath (
    with pkgs;
    [
      stdenv.cc.cc.lib
      portaudio
      zlib
    ]
  );
}
