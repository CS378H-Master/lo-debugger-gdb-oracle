{
  description = "lo-debugger-oracle: stock gdb driven to speak the CS 378H Project 4 debugger command set and transcript grammar";

  # nixos-22.05 carries the same toolchain generation as the Ubuntu 22.04 grading image:
  # gdb 12.1 (the version every golden was recorded with), gcc 11, binutils 2.38, llvm 14.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-22.05";

  outputs = { self, nixpkgs }:
    let
      # LO binaries are x86-64 ELF; gdb debugs them natively only on an x86-64 Linux host.
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };

      # Ubuntu's C start files (crt1.o, crti.o, crtn.o) carry no DWARF, so in the grading image a
      # program's own object is the first DWARF-carrying input of the link and its compile unit
      # sits at offset 0 of .debug_info, .debug_abbrev and .debug_line. nixpkgs' glibc keeps debug
      # information in those start files, which would push the unit to a later offset and break
      # any emitter that writes offset 0 for DW_AT_stmt_list or the abbreviation table. These
      # stripped copies restore the Ubuntu layout.
      crtNoDebug = pkgs.runCommand "glibc-crt-no-debug" { nativeBuildInputs = [ pkgs.binutils ]; } ''
        mkdir -p $out/lib
        for f in ${pkgs.glibc}/lib/*crt*.o; do
          objcopy --strip-debug "$f" "$out/lib/$(basename "$f")"
        done
      '';

      # `cc` and `gcc` as the grading image has them: the same gcc, told to take its start files
      # from the stripped copies above (-B adds a start-file search prefix).
      ccLikeUbuntu = pkgs.runCommand "cc-like-ubuntu" { } ''
        mkdir -p $out/bin
        for name in cc gcc; do
          cat > $out/bin/$name <<SH
        #!${pkgs.runtimeShell}
        exec ${pkgs.gcc}/bin/gcc -B${crtNoDebug}/lib/ "\$@"
        SH
          chmod +x $out/bin/$name
        done
      '';

      # Everything a team needs to turn `loc -g --emit-asm` output into a debuggable binary and
      # record a transcript: the assembler, the C linker driver, gdb with Python, llvm-dwarfdump
      # to verify the DWARF, and make for `make check`.
      toolchain = with pkgs; [
        ccLikeUbuntu
        gdb
        binutils
        gcc
        llvmPackages_14.llvm
        gnumake
      ];

      oracle = pkgs.stdenvNoCC.mkDerivation {
        pname = "lo-debugger-oracle";
        version = self.shortRev or self.dirtyShortRev or "dirty";
        src = self;
        nativeBuildInputs = [ pkgs.makeWrapper ];
        dontBuild = true;
        installPhase = ''
          mkdir -p $out
          cp -r bin oracle $out/
          chmod +x $out/bin/lo-debugger-oracle
          # The entry script finds oracle/ relative to its own path and needs gdb on PATH.
          wrapProgram $out/bin/lo-debugger-oracle --prefix PATH : ${pkgs.lib.makeBinPath [ pkgs.gdb ]}
        '';
        meta = {
          description = "gdb-based oracle for the CS 378H Project 4 debugger transcripts";
          mainProgram = "lo-debugger-oracle";
          platforms = [ system ];
        };
      };
    in
    {
      packages.${system} = {
        default = oracle;
        lo-debugger-oracle = oracle;
      };

      apps.${system}.default = {
        type = "app";
        program = "${oracle}/bin/lo-debugger-oracle";
        meta.description = oracle.meta.description;
      };

      devShells.${system}.default = pkgs.mkShell {
        packages = toolchain;
        shellHook = ''
          echo "lo-debugger-oracle shell: $(gdb --version | head -1), $(as --version | head -1), $(cc --version | head -1)"
          echo "bin/lo-debugger-oracle --batch <script> <binary>   records a transcript"
        '';
      };
    };
}
