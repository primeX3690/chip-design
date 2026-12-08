module ds1n28 (input wire [31:0] a, input wire [4:0] s, input wire dir, output wire [31:0] y);
    assign y = dir ? (a >> s) : (a << s);
endmodule
