// Negative control 2: 4-bit carry-lookahead adder from gates.
module cla_adder (input wire [3:0] a, input wire [3:0] b,
                  output wire [3:0] s, output wire cout);
    wire [3:0] g = a & b, p = a ^ b, c;
    assign c[0] = 1'b0;
    assign c[1] = g[0];
    assign c[2] = g[1] | (p[1] & g[0]);
    assign c[3] = g[2] | (p[2] & g[1]) | (p[2] & p[1] & g[0]);
    assign cout = g[3] | (p[3] & g[2]) | (p[3] & p[2] & g[1])
                | (p[3] & p[2] & p[1] & g[0]);
    assign s = p ^ c;
endmodule
