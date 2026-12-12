# frozen_string_literal: true

# Synchronize release metadata and the platform-specific TAPL MCP runtime in the
# Homebrew formulas checked out by the release workflow.

require "fileutils"
require "json"
require "optparse"
require "pathname"
require "rubygems/version"

options = {}
parser = OptionParser.new do |opts|
  opts.on("--pre-formula PATH", "Update or create the rolling prerelease formula") do |path|
    options[:pre_formula] = path
  end
  opts.on("--pre-alias PATH", "Create the taplctl@pre alias for the prerelease formula") do |path|
    options[:pre_alias] = path
  end
  opts.on("--retire-semantic TAP", "Migrate the legacy semantic formula to the stable formula") do |path|
    options[:retire_semantic] = path
  end
end

files = parser.parse(ARGV)
raise "Pass a Homebrew formula path or --pre-formula PATH" if files.empty? && !options[:pre_formula]
raise "--pre-alias requires --pre-formula" if options[:pre_alias] && !options[:pre_formula]

version = ENV.fetch("RELEASE_VERSION")
if options[:retire_semantic] && Gem::Version.new(version).prerelease?
  raise "Formula retirement requires a stable release"
end
if files.any? { |file| File.basename(file) == "taplctl-semantic.rb" }
  raise "taplctl-semantic has moved to taplctl"
end
wheel_url = ENV.fetch("WHEEL_URL")
wheel_sha256 = ENV.fetch("WHEEL_SHA256")

runtime_assets = {}
{ "macos" => %w[arm intel], "linux" => %w[arm intel] }.each do |os, architectures|
  runtime_assets[os] = {}
  architectures.each do |arch|
    target = "#{os.upcase}_#{arch == 'arm' ? 'ARM64' : 'X86_64'}"
    resources = { "mcp-runtime" => "MCP_RUNTIME" }
    resources["semantic-runtime"] = "SEMANTIC_RUNTIME" unless target == "MACOS_X86_64"
    runtime_assets[os][arch] = resources.transform_values do |prefix|
      [ENV.fetch("#{prefix}_#{target}_URL"), ENV.fetch("#{prefix}_#{target}_SHA256")]
    end
  end
end

RUNTIME_BEGIN = "# taplctl-mcp-runtime-begin"
RUNTIME_END = "# taplctl-mcp-runtime-end"
SMOKE_BEGIN = "# taplctl-mcp-smoke-begin"
SMOKE_END = "# taplctl-mcp-smoke-end"
SERVICE_RESTART_BEGIN = "# taplctl-service-restart-begin"
SERVICE_RESTART_END = "# taplctl-service-restart-end"
PRE_FORMULA_TEMPLATE = ENV["PRE_FORMULA_TEMPLATE"]
PEP_440_VERSION_PATTERN = '\\d+\\.\\d+\\.\\d+(?:(?:a|b|rc)\\d+)?'
FORMULA_CONFLICTS = {
  "taplctl" => %w[taplctl-pre],
  "taplctl-pre" => %w[taplctl],
}.freeze

def replacement_line(line, content)
  line.end_with?("\n") ? "#{content}\n" : content
end

def find_block_end(lines, start_index, indent)
  ((start_index + 1)...lines.length).find do |index|
    lines[index].match?(/^#{Regexp.escape(indent)}end\s*$/)
  end
end

def viewer_service_block(indent)
  [
    "#{indent}service do\n",
    "#{indent}  run [opt_bin/\"taplctl\", \"viewer\", \"--service\"]\n",
    "#{indent}  run_at_load true\n",
    "#{indent}  keep_alive successful_exit: false\n",
    "#{indent}  restart_delay 5\n",
    "#{indent}  log_path var/\"log/taplctl-viewer.log\"\n",
    "#{indent}  error_log_path var/\"log/taplctl-viewer.log\"\n",
    "#{indent}end\n",
  ]
end

def upsert_viewer_service_block(lines, indent)
  service_start = lines.index { |line| line.match?(/^#{Regexp.escape(indent)}service\s+do\s*$/) }
  if service_start
    service_end = find_block_end(lines, service_start, indent)
    raise "Could not find end of service block" unless service_end

    lines[service_start..service_end] = viewer_service_block(indent)
    return
  end

  install_start = lines.index { |line| line.match?(/^#{Regexp.escape(indent)}def install\s*$/) }
  raise "Could not find install block for service insertion" unless install_start

  install_end = find_block_end(lines, install_start, indent)
  raise "Could not find end of install block for service insertion" unless install_end

  insert_index = install_end + 1
  block = ["\n", *viewer_service_block(indent)]
  block << "\n" unless lines[insert_index]&.match?(/^\s*$/)
  lines.insert(insert_index, *block)
end

def running_service_restart_block(indent)
  [
    "#{indent}#{SERVICE_RESTART_BEGIN}\n",
    "#{indent}def prepare_semantic_model\n",
    "#{indent}  return unless (libexec/\"tapl-models\").symlink?\n",
    "\n",
    "#{indent}  system libexec/\"bin/python\", \"-I\", \"-B\", \"-m\", \"taplctl.semantic_setup\"\n",
    "#{indent}rescue StandardError\n",
    "#{indent}  opoo \"Semantic search setup failed. Text search remains available.\"\n",
    "#{indent}end\n",
    "\n",
    "#{indent}def post_install\n",
    "#{indent}  prepare_semantic_model\n",
    "\n",
    "#{indent}  if OS.mac?\n",
    "#{indent}    quiet_system \"/bin/launchctl\", \"kill\", \"SIGTERM\", \"gui/\#{Process.uid}/\#{plist_name}\"\n",
    "#{indent}  elsif OS.linux?\n",
    "#{indent}    systemctl = which(\"systemctl\")\n",
    "#{indent}    if systemctl\n",
    "#{indent}      quiet_system systemctl, \"--user\", \"daemon-reload\"\n",
    "#{indent}      quiet_system systemctl, \"--user\", \"try-restart\", service_name\n",
    "#{indent}    end\n",
    "#{indent}  end\n",
    "#{indent}end\n",
    "#{indent}#{SERVICE_RESTART_END}\n",
  ]
end

def upsert_running_service_restart_block(lines, indent)
  restart_lines = running_service_restart_block(indent)
  start_index = lines.index { |line| line.strip == SERVICE_RESTART_BEGIN }
  end_index = lines.index { |line| line.strip == SERVICE_RESTART_END }
  if start_index || end_index
    complete_markers = start_index && end_index && end_index >= start_index
    raise "Incomplete marked block #{SERVICE_RESTART_BEGIN}" unless complete_markers

    lines[start_index..end_index] = restart_lines
    return
  end

  existing_post_install = lines.index { |line| line.match?(/^#{Regexp.escape(indent)}def post_install\s*$/) }
  raise "Refusing to overwrite unmanaged post_install block" if existing_post_install

  install_start = lines.index { |line| line.match?(/^#{Regexp.escape(indent)}def install\s*$/) }
  raise "Could not find install block for service restart insertion" unless install_start

  install_end = find_block_end(lines, install_start, indent)
  raise "Could not find end of install block for service restart insertion" unless install_end

  insert_index = install_end + 1
  block = ["\n", *restart_lines]
  block << "\n" unless lines[insert_index]&.match?(/^\s*$/)
  lines.insert(insert_index, *block)
end

def runtime_resource_block(indent, assets)
  lines = ["#{indent}#{RUNTIME_BEGIN}\n"]
  { "macos" => "on_macos", "linux" => "on_linux" }.each do |os, os_dsl|
    lines << "#{indent}#{os_dsl} do\n"
    { "arm" => "on_arm", "intel" => "on_intel" }.each do |arch, arch_dsl|
      lines << "#{indent}  #{arch_dsl} do\n"
      assets.fetch(os).fetch(arch).each do |name, (url, sha256)|
        lines << "#{indent}    resource \"#{name}\" do\n"
        lines << "#{indent}      url \"#{url}\"\n"
        lines << "#{indent}      sha256 \"#{sha256}\"\n"
        lines << "#{indent}    end\n"
      end
      lines << "#{indent}  end\n"
    end
    lines << "#{indent}end\n"
  end
  lines.concat([
    "\n",
    "#{indent}def semantic_supported?\n",
    "#{indent}  return Hardware::CPU.arm? && MacOS.version >= :sonoma if OS.mac?\n",
    "\n",
    "#{indent}  quiet_system Formula[\"python@3.12\"].opt_bin/\"python3.12\", \"-c\",\n",
    "#{indent}               \"import os, sys; v = os.confstr('CS_GNU_LIBC_VERSION').split()[1]; sys.exit(tuple(map(int, v.split('.'))) < (2, 28))\"\n",
    "#{indent}end\n",
    "\n",
    "#{indent}def install_semantic_runtime(pip_install)\n",
    "#{indent}  unless semantic_supported?\n",
    "#{indent}    opoo \"Semantic search is unsupported on this platform. Text search remains available.\"\n",
    "#{indent}    return\n",
    "#{indent}  end\n",
    "\n",
    "#{indent}  resource(\"semantic-runtime\").stage do\n",
    "#{indent}    wheels = Pathname.glob(\"*.whl\")\n",
    "#{indent}    raise \"Could not find semantic wheels\" if wheels.empty?\n",
    "\n",
    "#{indent}    system *pip_install, *wheels\n",
    "#{indent}  end\n",
    "\n",
    "#{indent}  # Homebrew runs post_install with a temporary HOME. Keep models across upgrades.\n",
    "#{indent}  models = var/\"tapl/models\"\n",
    "#{indent}  models.mkpath\n",
    "#{indent}  libexec.install_symlink models => \"tapl-models\"\n",
    "#{indent}rescue StandardError => e\n",
    "#{indent}  opoo \"Could not install semantic search dependencies (\#{e.message}). Text search remains available.\"\n",
    "#{indent}end\n",
  ])
  lines << "#{indent}#{RUNTIME_END}\n"
  lines
end

def upsert_marked_block(lines, begin_marker, end_marker, replacement, insert_index)
  start_index = lines.index { |line| line.strip == begin_marker }
  end_index = lines.index { |line| line.strip == end_marker }
  if start_index || end_index
    raise "Incomplete marked block #{begin_marker}" unless start_index && end_index && end_index >= start_index

    lines[start_index..end_index] = replacement
  else
    lines.insert(insert_index, *replacement, "\n")
  end
end

def install_block(indent)
  [
    "#{indent}def install\n",
    "#{indent}  wheel = Pathname.glob(\"*.whl\").first\n",
    "#{indent}  raise \"Could not find taplctl wheel\" unless wheel\n",
    "\n",
    "#{indent}  wheelhouse = buildpath/\"wheelhouse\"\n",
    "#{indent}  wheelhouse.mkpath\n",
    "#{indent}  resource(\"mcp-runtime\").stage { wheelhouse.install Dir[\"*.whl\"] }\n",
    "\n",
    "#{indent}  dependency_wheels = wheelhouse.glob(\"*.whl\")\n",
    "#{indent}  raise \"Could not find dependency wheels\" if dependency_wheels.empty?\n",
    "#{indent}  virtualenv_create(libexec, \"python3.12\", system_site_packages: false)\n",
    "#{indent}  pip_install = [\"python3.12\", \"-m\", \"pip\", \"--python=\#{libexec}/bin/python\", \"install\",\n",
    "#{indent}                 \"--no-index\", \"--no-deps\", \"--no-compile\"]\n",
    "#{indent}  system *pip_install, *dependency_wheels\n",
    "#{indent}  system *pip_install, wheel\n",
    "#{indent}  bin.install_symlink libexec/\"bin/taplctl\"\n",
    "#{indent}  bin.install_symlink libexec/\"bin/tapl-mcp\"\n",
    "#{indent}  bin.install_symlink libexec/\"bin/tapl-hook\"\n",
    "#{indent}  install_semantic_runtime(pip_install)\n",
    "#{indent}end\n",
  ]
end

def smoke_test_block(indent)
  [
    "#{indent}  #{SMOKE_BEGIN}\n",
    "#{indent}  assert_path_exists bin/\"tapl-mcp\"\n",
    "#{indent}  assert_path_exists bin/\"tapl-hook\"\n",
    "#{indent}  system libexec/\"bin/python\", \"-c\",\n",
    "#{indent}         \"from mcp.server import MCPServer; from taplctl.mcp_server import create_server; assert create_server()\"\n",
    "#{indent}  if semantic_supported?\n",
    "#{indent}    system libexec/\"bin/python\", \"-c\", \"import numpy, onnxruntime, sqlite_vec, tokenizers\"\n",
    "#{indent}  end\n",
    "#{indent}  #{SMOKE_END}\n",
  ]
end

def formula_version(lines, file)
  version_line = lines.find { |line| line.match?(/^\s*version\s+["'][^"']+["']/) }
  raise "Could not find version in #{file}" unless version_line

  Gem::Version.new(version_line[/^\s*version\s+["']([^"']+)["']/, 1])
rescue ArgumentError => error
  raise "Could not parse version in #{file}: #{error.message}"
end

def normalize_formula_class(lines, class_name, file)
  class_index = lines.index { |line| line.match?(/^class\s+\S+\s+<\s+Formula\s*$/) }
  raise "Could not find formula class in #{file}" unless class_index

  lines[class_index] = replacement_line(lines[class_index], "class #{class_name} < Formula")
end

def normalize_formula_conflicts(lines, formula_name)
  conflicts = FORMULA_CONFLICTS[formula_name]
  return unless conflicts

  known_formula_names = FORMULA_CONFLICTS.keys + ["taplctl-semantic"]
  lines.reject! do |line|
    match = line.match(/^\s*conflicts_with\s+["']([^"']+)["']/)
    match && known_formula_names.include?(match[1])
  end

  dependency_index = lines.rindex { |line| line.match?(/^\s*depends_on\b/) }
  raise "Could not find dependency block for #{formula_name}" unless dependency_index

  insert_index = dependency_index + 1
  lines.delete_at(insert_index) while lines[insert_index]&.strip == ""
  conflict_lines = conflicts.map do |conflict|
    %(  conflicts_with "#{conflict}", because: "both install the taplctl executable"\n)
  end
  lines.insert(insert_index, "\n", *conflict_lines, "\n")
end

def normalize_version_test(lines)
  stable_pattern = '\\d+\\.\\d+\\.\\d+\\z'
  lines.map! do |line|
    next line unless line.include?("assert_match") && line.include?("taplctl")

    line.sub(stable_pattern, "#{PEP_440_VERSION_PATTERN}\\z")
  end
end

def update_formula(file, version, wheel_url, wheel_sha256, runtime_assets, formula_name: nil, class_name: nil)
  lines = File.readlines(file)

  incoming_version = Gem::Version.new(version)
  current_version = formula_version(lines, file)
  if incoming_version < current_version
    warn "Skipping #{file}: #{version} is older than #{current_version}"
    return false
  end

  caveats = lines.index { |line| line.match?(/^  def caveats\s*$/) }
  if caveats
    finish = find_block_end(lines, caveats, "  ")
    raise "Unterminated caveats in #{file}" unless finish
    if lines[caveats..finish].any? { |line| line.include?("Semantic search dependencies are not installed") }
      lines.slice!(caveats..finish)
      lines.delete_at(caveats) if lines[caveats]&.strip == ""
    end
  end
  normalize_formula_class(lines, class_name, file) if class_name
  normalize_formula_conflicts(lines, formula_name) if formula_name
  normalize_version_test(lines)

  version_index = lines.index { |line| line.match?(/^(\s*)version\s+[\"'][^\"']+[\"'](.*)$/) }
  raise "Could not update version in #{file}" unless version_index

  version_match = lines[version_index].match(/^(\s*)version\s+[\"'][^\"']+[\"'](.*)$/)
  lines[version_index] = replacement_line(
    lines[version_index],
    "#{version_match[1]}version \"#{version}\"#{version_match[2]}",
  )

  url_index = lines.index { |line| line.match?(/^(\s*)url\s+[\"'][^\"']+[\"'](.*)$/) }
  raise "Could not update url in #{file}" unless url_index

  url_match = lines[url_index].match(/^(\s*)url\s+[\"'][^\"']+[\"'](.*)$/)
  url_indent = url_match[1]
  lines[url_index] = replacement_line(lines[url_index], "#{url_indent}url \"#{wheel_url}\"")

  sha_index = lines.index { |line| line.match?(/^#{Regexp.escape(url_indent)}sha256\b/) }
  sha_line = "#{url_indent}sha256 \"#{wheel_sha256}\""
  if sha_index
    lines[sha_index] = replacement_line(lines[sha_index], sha_line)
  else
    sha_insert_index = version_index > url_index ? version_index + 1 : url_index + 1
    lines.insert(sha_insert_index, "#{sha_line}\n")
  end

  install_start = lines.index { |line| line.match?(/^(\s*)def install\s*$/) }
  raise "Could not find install block in #{file}" unless install_start

  indent = lines[install_start].match(/^(\s*)/)[1]
  unless lines.any? { |line| line.match?(/^#{Regexp.escape(indent)}preserve_rpath\s*(?:#.*)?$/) }
    lines.insert(install_start,
                 "#{indent}# Preserve the Developer ID signatures on runtime wheel dylibs.\n",
                 "#{indent}preserve_rpath\n", "\n")
    install_start += 3
  end
  runtime_lines = runtime_resource_block(indent, runtime_assets)
  upsert_marked_block(lines, RUNTIME_BEGIN, RUNTIME_END, runtime_lines, install_start)

  install_start = lines.index { |line| line.match?(/^#{Regexp.escape(indent)}def install\s*$/) }
  install_end = find_block_end(lines, install_start, indent)
  raise "Could not find end of install block in #{file}" unless install_end

  lines[install_start..install_end] = install_block(indent)
  upsert_running_service_restart_block(lines, indent)
  upsert_viewer_service_block(lines, indent)

  test_start = lines.index { |line| line.match?(/^#{Regexp.escape(indent)}test\s+do\s*$/) }
  raise "Could not find test block in #{file}" unless test_start

  smoke_lines = smoke_test_block(indent)
  upsert_marked_block(lines, SMOKE_BEGIN, SMOKE_END, smoke_lines, test_start + 1)

  File.write(file, lines.join)
  true
end

def retire_semantic_formula(tap, version)
  stable = File.join(tap, "Formula", "taplctl.rb")
  installed_formula_version = formula_version(File.readlines(stable), stable)
  return unless installed_formula_version == Gem::Version.new(version)

  renames_path = File.join(tap, "formula_renames.json")
  renames = File.exist?(renames_path) ? JSON.parse(File.read(renames_path)) : {}
  unless renames.is_a?(Hash) && renames.fetch("taplctl-semantic", "taplctl") == "taplctl"
    raise "Unexpected Homebrew rename metadata: #{renames_path}"
  end
  renames["taplctl-semantic"] = "taplctl"
  File.write(renames_path, JSON.pretty_generate(renames.sort.to_h) + "\n")
  FileUtils.rm_f(File.join(tap, "Formula", "taplctl-semantic.rb"))
end

files.each do |file|
  update_formula(
    file,
    version,
    wheel_url,
    wheel_sha256,
    runtime_assets,
    formula_name: File.basename(file, ".rb"),
  )
end

retire_semantic_formula(options[:retire_semantic], version) if options[:retire_semantic]

if options[:pre_formula]
  pre_formula = options[:pre_formula]
  unless File.exist?(pre_formula)
    template = PRE_FORMULA_TEMPLATE || files.first
    raise "PRE_FORMULA_TEMPLATE or a positional formula is required to create #{pre_formula}" unless template
    raise "Could not find prerelease formula template: #{template}" unless File.file?(template)

    FileUtils.mkdir_p(File.dirname(pre_formula))
    FileUtils.cp(template, pre_formula)
  end

  update_formula(
    pre_formula,
    version,
    wheel_url,
    wheel_sha256,
    runtime_assets,
    formula_name: "taplctl-pre",
    class_name: "TaplctlPre",
  )

  if options[:pre_alias]
    pre_alias = options[:pre_alias]
    FileUtils.mkdir_p(File.dirname(pre_alias))
    relative_target = Pathname.new(File.expand_path(pre_formula)).relative_path_from(
      Pathname.new(File.expand_path(File.dirname(pre_alias))),
    ).to_s
    if File.symlink?(pre_alias)
      File.unlink(pre_alias) unless File.readlink(pre_alias) == relative_target
    elsif File.exist?(pre_alias)
      raise "Refusing to replace non-symlink prerelease alias: #{pre_alias}"
    end
    File.symlink(relative_target, pre_alias) unless File.symlink?(pre_alias)
  end
end
