module ds1n7 (input wire [11:0] a, input wire [11:0] b, input wire [11:0] c, input wire [11:0] d, output wire [11:0] y);
    assign y = (((a & b) - c) + d);
endmodule
