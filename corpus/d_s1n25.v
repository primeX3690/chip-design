module ds1n25 (input wire [11:0] a, input wire [11:0] b, input wire [11:0] c, output wire [11:0] y);
    assign y = ((a | b) ^ c);
endmodule
