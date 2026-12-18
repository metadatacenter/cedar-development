class CedarOpensearch < Formula
  desc "OpenSearch for the CEDAR native stack"
  homepage "https://opensearch.org/"
  url "https://artifacts.opensearch.org/releases/core/opensearch/2.19.9/opensearch-min-2.19.9-linux-arm64.tar.gz"
  version "2.19.9"
  sha256 "cb308fcc9675cd9ca9db1d414d00fffd14f460bd3f821aa5fcc6d089aa31e2f6"
  license "Apache-2.0"

  depends_on :macos
  depends_on arch: :arm64

  def install
    # Take only the portable JVM distribution and shell scripts. Omit the Linux
    # JDK and systemd module. Use the same macOS Java 17 as the CEDAR services.
    libexec.install "lib", "bin"
    (libexec/"modules").install Dir["modules/*"] - ["modules/systemd"]
    inreplace libexec/"bin/opensearch-env", "OPENSEARCH_BUNDLED_JDK=true", "OPENSEARCH_BUNDLED_JDK=false"
    java = Utils.safe_popen_read("/usr/libexec/java_home", "-v", "17").strip
    %w[opensearch opensearch-keystore opensearch-plugin opensearch-shard].each do |tool|
      (bin/tool).write_env_script libexec/"bin"/tool, OPENSEARCH_JAVA_HOME: java
    end
    inreplace "config/opensearch.yml" do |s|
      s.sub!(/^#cluster.name: .*/, "cluster.name: opensearch_cedar")
      s.sub!(/^#path.data: .*/, "path.data: #{var}/lib/opensearch")
      s.sub!(/^#path.logs: .*/, "path.logs: #{var}/log/opensearch")
    end
    inreplace "config/jvm.options", "logs/gc.log", "#{var}/log/opensearch/gc.log"
    (etc/"opensearch").install Dir["config/*"]
    ln_s etc/"opensearch", libexec/"config"
    %w[plugins extensions].each { |name| ln_s var/"opensearch"/name, libexec/name }
  end

  def post_install
    %w[lib/opensearch log/opensearch opensearch/plugins opensearch/extensions].each { |dir| (var/dir).mkpath }
    (etc/"opensearch/jvm.options.d").mkpath
    system bin/"opensearch-keystore", "create" unless (etc/"opensearch/opensearch.keystore").exist?
  end

  service do
    run opt_bin/"opensearch"
    working_dir var
    log_path var/"log/opensearch.log"
    error_log_path var/"log/opensearch.log"
  end

  test do
    assert_match "Version: #{version}", shell_output("#{bin}/opensearch --version")
  end
end
