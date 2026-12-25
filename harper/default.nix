{
  pkgs,
  lib ? pkgs.lib,
  # Sparse checkout of the Harper monorepo; only lint-framework's source is
  # needed at build time. Identity is pinned to Harper v3.2.0.
  harperSrc ? pkgs.fetchgit {
    url = "https://github.com/Automattic/harper.git";
    rev = "ea9ab1b8f95be99a5d4040c53be92a6c2ad7f7f3";
    sparseCheckout = [ "packages/lint-framework/src" ];
    hash = "sha256-YAlUKX/eZokwOHmTjo9IHUZfM9nyMQDkfS/tBcOWiT0=";
  },
}:

pkgs.buildNpmPackage {
  pname = "quitebrowser-ext-harper";
  version = "0.1.0";
  src = ./.;

  npmDepsHash = "sha256-YUe03BlAdJWhYVIuvxffA8NcMuq4ygE5Er53WaQ6OxY=";

  env.HARPER_SRC = "${harperSrc}";

  installPhase = ''
    runHook preInstall
    rm -rf extensions/__pycache__
    mkdir -p $out/harper/LICENSES
    cp register.py $out/harper/
    cp -r extensions $out/harper/
    cp LICENSES/harper-APACHE-2.0.txt $out/harper/LICENSES/
    runHook postInstall
  '';

  meta = {
    description = "Harper grammar checker integration for qutebrowser";
    license = lib.licenses.asl20;
  };
}
