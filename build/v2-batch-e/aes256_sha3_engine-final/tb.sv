module tb;
    reg clk=0, rst=1, start=0, mode_sha3=0;
    reg [255:0] aes_key=256'h000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f;
    reg [127:0] aes_plaintext=128'h00112233445566778899aabbccddeeff;
    reg sha_init=0, sha_last=0;
    reg [7:0] sha_bytes=0;
    reg [1087:0] sha_block=0;
    wire busy, done, invalid;
    wire [127:0] aes_ciphertext;
    wire [255:0] sha_digest;
    aes256_sha3_engine dut(.*);
    always #5 clk=!clk;
    task launch;
        begin
            start=1; @(negedge clk); start=0;
            wait(done); @(negedge clk);
        end
    endtask
    initial begin
        repeat (2) @(negedge clk); rst=0;
        launch;
        if (aes_ciphertext != 128'h8ea2b7ca516745bfeafc49904b496089) $fatal(1,"AES-256 known answer");
        mode_sha3=1; sha_init=1; sha_last=1; sha_bytes=3; sha_block=24'h636261;
        launch;
        if (sha_digest != 256'h3a985da74fe225b2045c172d6bd390bd855f086e3e9d525b46bfe24511431532) $fatal(1,"SHA3-256 abc");
        sha_bytes=136; sha_block=0;
        launch;
        if (sha_digest != 256'he772c9cf9eb9c991cdfcf125001b454fdbc0a95f188d1b4c844aa032ad6e075e) $fatal(1,"SHA3-256 extra padding block");
        sha_last=0;
        launch;
        sha_init=0; sha_last=1; sha_bytes=3; sha_block=24'h636261;
        launch;
        if (sha_digest != 256'h0123c1ba68265a66376b7621b6589fe2cd322ba10dcf9d253226b17a08e85bb7) $fatal(1,"SHA3-256 stream");
        $display("IP_TEST_PASS"); $finish;
    end
    initial begin #10000; $fatal(1,"crypto timeout"); end
endmodule
