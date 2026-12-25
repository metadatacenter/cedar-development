class CedarRedis < Formula
  desc "Redis for the CEDAR native stack"
  homepage "https://redis.io/"
  url "https://download.redis.io/releases/redis-7.2.17.tar.gz"
  sha256 "07c679c013fd82513299733bddf91999bbbc830351ec9ea985a533b09a595d76"
  license "BSD-3-Clause"

  depends_on :macos

  def install
    # Homebrew core has no Redis 7.2 formula, so build the locked release from source. The stack
    # connects over the loopback interface only, so TLS support and its OpenSSL dependency stay out.
    system "make", "install", "PREFIX=#{prefix}", "CC=#{ENV.cc}"
    inreplace "redis.conf" do |s|
      s.gsub! "/var/run/redis_6379.pid", var/"run/redis.pid"
      s.gsub! "dir ./", "dir #{var}/db/redis/"
      s.sub!(/^bind .*$/, "bind 127.0.0.1 ::1")
    end
    # An existing redis.conf stays in use, and Homebrew leaves this one beside it.
    etc.install "redis.conf"
  end

  def post_install
    %w[run db/redis log].each { |dir| (var/dir).mkpath }
  end

  service do
    run [opt_bin/"redis-server", etc/"redis.conf"]
    keep_alive true
    working_dir var
    log_path var/"log/redis.log"
    error_log_path var/"log/redis.log"
  end

  test do
    assert_match "v=#{version} ", shell_output("#{bin}/redis-server --version")
  end
end
