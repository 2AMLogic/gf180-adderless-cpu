// Negative control 4: an adder reached only through one setting of a mux.
module mux_adder (input wire sel, input wire [3:0] a, input wire [3:0] b,
                  output wire [3:0] y);
    wire [3:0] c, s, g = a & b, p = a ^ b;
    assign c[0] = 1'b0;
    assign c[1] = g[0];
    assign c[2] = g[1] | (p[1] & c[1]);
    assign c[3] = g[2] | (p[2] & c[2]);
    assign s = p ^ c;
    assign y = sel ? s : (a & b);
endmodule
