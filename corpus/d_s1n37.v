module ds1n37 (input wire [15:0] a, input wire [15:0] b, input wire [15:0] c, input wire [15:0] d, output wire [15:0] y);
    assign y = (((a ^ b) - c) - d);
endmodule
