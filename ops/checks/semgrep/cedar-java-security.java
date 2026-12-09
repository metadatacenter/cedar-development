package org.metadatacenter.example;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.File;
import java.io.FileWriter;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.http.HttpClient;
import java.nio.charset.StandardCharsets;
import java.util.regex.Pattern;
import javax.xml.parsers.DocumentBuilderFactory;

class SemgrepJavaFixtures {

  void dynamicRegex(String authoredPattern) {
    // ruleid: cedar-dynamic-regex-compile
    Pattern.compile(authoredPattern);
    // ok: cedar-dynamic-regex-compile
    Pattern.compile("^[a-z0-9]+$");
  }

  void redirectPolicy() {
    // ruleid: cedar-http-redirect-following
    HttpClient.newBuilder().followRedirects(HttpClient.Redirect.ALWAYS);
    // ok: cedar-http-redirect-following
    HttpClient.newBuilder().followRedirects(HttpClient.Redirect.NEVER);
  }

  void xmlParsing() throws Exception {
    // ruleid: cedar-xml-parser-without-xxe-hardening
    DocumentBuilderFactory unsafe = DocumentBuilderFactory.newInstance();
    unsafe.newDocumentBuilder();

    // ok: cedar-xml-parser-without-xxe-hardening
    DocumentBuilderFactory safe = DocumentBuilderFactory.newInstance();
    safe.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
  }

  void processExec(String arg) throws Exception {
    // ruleid: cedar-process-execution
    new ProcessBuilder("sh", "-c", arg).start();
  }

  void jacksonTyping(ObjectMapper mapper) {
    // ruleid: cedar-jackson-default-typing
    mapper.enableDefaultTyping();
  }

  void charsetIo(File f, InputStream is, String s) throws Exception {
    // ruleid: cedar-default-charset-io
    new FileWriter(f);
    // ruleid: cedar-default-charset-io
    new InputStreamReader(is);
    // ruleid: cedar-default-charset-io
    s.getBytes();

    // ok: cedar-default-charset-io
    new FileWriter(f, StandardCharsets.UTF_8);
    // ok: cedar-default-charset-io
    new InputStreamReader(is, StandardCharsets.UTF_8);
    // ok: cedar-default-charset-io
    s.getBytes(StandardCharsets.UTF_8);
  }
}
