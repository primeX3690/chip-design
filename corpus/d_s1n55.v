module ds1n55 (input wire [15:0] a, input wire [15:0] b, input wire [15:0] c, input wire [15:0] d, input wire [15:0] e, output wire [15:0] y);
    assign y = ((((a | b) | c) ^ d) ^ e);
endmodule
