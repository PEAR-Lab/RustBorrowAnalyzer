# Rust Borrowing Analyzer

**Disclaimer: (vibe) coded in a day for fun. Use at your own risk.**

A command-line tool for analyzing Rust variable lifetimes, borrows, and moves. It uses `rustc`'s NLL (Non-Lexical Lifetimes) facts and MIR (Mid-level Intermediate Representation) dumps to generate a detailed history of each variable.

This tool helps you visualize and debug complex borrow-checking and ownership issues by showing you the precise source code location for events like variable creation, borrows, moves, and drops.

## Prerequisites

  * **Rust Nightly Toolchain**: Required to use the unstable `-Z` compiler flags.
  * **Python 3**: Used for parsing and summarizing the compiler output.
  * **`cargo`** and **`rustup`**: Must be available in your system's `PATH`.
  * **Optional**: `ripgrep` (`rg`) is recommended for significantly faster MIR file scanning.

You can install the nightly toolchain by running:

```bash
rustup install nightly
```

## Usage

### Basic Analysis

Navigate to the root directory of your Rust project and execute the main script:

```bash
cd /path/to/your/rust/project
/path/to/nll_lifetime.sh
```

Copying the entire `rust_borrowing_analyzer` folder (or at least both `nll_lifetime.sh` and `summarize_lifetimes_by_source.py`) into your project is sufficient—the script automatically runs the bundled Python summarizer from the same directory as the shell script.

This script will perform the following steps:

1.  Compile the crate using the nightly toolchain to generate NLL facts in `./nll-facts/`.
2.  Re-compile to dump the MIR with source spans into `./mir_dump/`.
3.  Run the Python summarizer script to parse, correlate, and analyze the generated files.
4.  Print a human-readable summary to the console.
5.  Generate detailed CSV reports in the facts directory (e.g., `./nll-facts/`).

### Command-Line Options

The `nll_lifetime.sh` script accepts several options for configuration:

```bash
./nll_lifetime.sh [options]

Options:
  --crate-dir DIR       Crate root directory (default: current directory)
  --facts-dir DIR       Output dir for NLL facts (default: ./nll-facts)
  --mir-dir DIR         Output dir for MIR dumps (default: ./mir_dump)
  --toolchain NAME      Rustup toolchain to use (default: nightly)
  --summarizer PATH     Path to summarize_lifetimes_by_source.py
  --skip-summary        Skip running the Python summarizer
  --no-clean            Keep existing facts/MIR output directories
  -h, --help            Show this help message
```

### Environment Variables

Configuration can also be provided via environment variables:

```bash
export CRATE_DIR=/path/to/crate
export FACTS_DIR=/custom/facts/dir
export MIR_DIR=/custom/mir/dir
export TOOLCHAIN=nightly-2024-01-01
./nll_lifetime.sh
```

### Filtering the Analysis

For large projects, it's often useful to run the Python summarizer directly to filter for specific functions or variables.

```bash
# Analyze only the 'main' and 'process_data' functions
python3 summarize_lifetimes_by_source.py \
  --facts-root ./nll-facts \
  --mir-dir ./mir_dump \
  --function main \
  --function process_data

# Analyze only the 'my_variable' and 'another_var' variables
python3 summarize_lifetimes_by_source.py \
  --facts-root ./nll-facts \
  --mir-dir ./mir_dump \
  --var my_variable \
  --var another_var

# Combine filters
python3 summarize_lifetimes_by_source.py \
  --facts-root ./nll-facts \
  --mir-dir ./mir_dump \
  --function main \
  --var x \
  --var y

# Disable CSV output
python3 summarize_lifetimes_by_source.py \
  --facts-root ./nll-facts \
  --mir-dir ./mir_dump \
  --no-csv
```

## Example Output

Given the following Rust code:

```rust
fn main() {
    let mut x = vec![1, 2, 3];
    let y = &x;
    println!("{:?}", y);
    x.push(4);
}
```

The tool will produce this output:

```
=== Function: main ===
var | created_at | moved_at | borrowed_spans | dead_at
-|-|-|-|-
x | src/main.rs:2:13 |  | borrow#1:src/main.rs:3:13..src/main.rs:4:24(killed) | src/main.rs:5:14
y | src/main.rs:3:9 |  |  | src/main.rs:4:24
  history for x:
    src/main.rs:2:13: created
    src/main.rs:3:13: borrow#1 start
    src/main.rs:4:24: borrow#1 killed
    src/main.rs:5:14: dropped
  history for y:
    src/main.rs:3:9: created
    src/main.rs:4:20: used
    src/main.rs:4:24: dropped
```

## Understanding the Output

### Summary Table

  * **var**: The name of the variable in source code.
  * **created\_at**: Source location where the variable is initialized.
  * **moved\_at**: Source location(s) where the variable is moved.
  * **borrowed\_spans**: A list of borrows, showing `borrow#N:start..end(kind)`.
  * **dead\_at**: Source location where the variable is dropped or goes out of scope.

### Event History

The detailed history provides a chronological log of all events for a variable:

  * **created**: Variable initialization.
  * **parameter**: Variable is a function parameter.
  * **used**: The variable was read or accessed.
  * **moved**: Ownership of the variable was transferred.
  * **borrow\#N start**: A borrow of the variable begins.
  * **borrow\#N killed/invalidated**: The borrow ends.
  * **dropped**: The variable was destroyed.
  * **passed to function::param**: Variable was passed as an argument to another function.
  * **argument from function::var**: Variable was received as an argument from another function.

### Borrow End Kinds

  * **killed**: The borrow ended normally after its last use.
  * **invalidated**: The borrow was ended by the compiler, typically due to a conflicting mutation or move of the original variable. This is often the cause of a borrow check error.
  * **open**: The borrow extends to the end of its enclosing scope.

## Output Files

  * **Console**: A human-readable summary table and event history.
  * **CSV Files**: For each analyzed function, a `<function>_lifetime_by_source.csv` file is created in the facts directory, suitable for import into spreadsheets or other analysis tools.

## Use Cases

  * **Debugging Lifetime Errors**: Pinpoint the exact start and end of borrows that conflict.
  * **Understanding Move Errors**: Track where ownership of a variable is transferred.
  * **Optimizing Code**: Identify variables with unnecessarily long lifetimes.
  * **Learning Rust**: Visualize how the borrow checker and ownership rules work in practice.

## How It Works

1.  **Extract NLL Facts**: Runs `cargo rustc` with `-Z nll-facts` to dump the borrow checker's internal data (loan regions, variable relationships, etc.).
2.  **Dump MIR**: Runs `cargo rustc` with `-Z dump-mir=all` to get the Mid-level IR, which includes span information linking it to the source code.
3.  **Parse & Correlate**: The Python script parses the MIR to build a map from internal compiler points (e.g., `Mid(bb0[2])`) to source locations (e.g., `src/main.rs:3:13`).
4.  **Summarize**: It connects the NLL facts to the MIR locations and source variable names (from debug info) to produce the final lifetime history.

## Limitations

  * **Requires Nightly Rust**: This tool is fundamentally dependent on unstable compiler flags (`-Z`), which may change or be removed in future Rust versions.
  * **Compiler-Generated Temporaries**: The output may include compiler-generated temporary variables, which can add noise to the analysis.
  * **Works on Failing Code**: The tool will attempt to analyze whatever partial facts and MIR `rustc` generates, even if the code does not fully compile. This can be useful but may also lead to incomplete results.

## Troubleshooting

  * **No MIR dumps with spans detected**: Ensure you are using a recent nightly toolchain. Check that the `mir_dump/` directory is being populated.
  * **No facts found**: Check that the `nll-facts/` directory exists and contains `.facts` files. Try running without the `--no-clean` flag to ensure fresh data is generated.
  * **`cargo rustc` warnings/errors**: The tool will continue despite compilation failures to analyze partial output. Check the `cargo` output for errors that might prevent MIR or facts from being generated at all.
