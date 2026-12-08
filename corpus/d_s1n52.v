module ds1n52 (input wire [7:0] a, input wire [2:0] s, input wire dir, output wire [7:0] y);
    assign y = dir ? (a >> s) : (a << s);
endmodule
