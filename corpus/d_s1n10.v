module ds1n10 (input wire [15:0] a, input wire [3:0] s, input wire dir, output wire [15:0] y);
    assign y = dir ? (a >> s) : (a << s);
endmodule
